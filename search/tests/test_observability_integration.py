"""Wire-level OTLP/HTTP and OpenSearch telemetry; no monitoring stack required."""

import asyncio
import os
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import AnyHttpUrl

from search_service.app import create_app
from search_service.config import Settings
from search_service.infrastructure.opensearch.client import create_client
from search_service.telemetry import Telemetry

pytestmark = pytest.mark.integration


@dataclass
class Receiver:
    url: str = ""
    requests: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    result = Receiver()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            result.requests.append((self.path, dict(self.headers), body))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            result.requests.append((self.path, dict(self.headers), b""))
            body = b'{"status":"yellow"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    result.url = f"http://127.0.0.1:{server.server_port}"
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield result
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_otlp_http_export_is_valid_protobuf_with_service_resource(
    receiver: Receiver,
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
) -> None:
    settings = Settings(
        environment="test",
        otel_traces_exporter="otlp",
        otel_service_name="search-wire-test",
        otel_exporter_otlp_endpoint=AnyHttpUrl(receiver.url + "/telemetry"),
        otel_exporter_otlp_headers="x-collector-key=private-collector-key",
    )
    app = create_app(settings)
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    search_payload["query"] = "private-query-wire-marker"
    with TestClient(app, headers=auth_headers) as client:
        response = client.post(
            "/internal/v1/search",
            json=search_payload,
            headers={
                "X-Request-ID": "wire-request",
                "traceparent": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01",
            },
        )
        assert response.status_code == 200
    assert len(receiver.requests) == 1
    path, headers, payload = receiver.requests[0]
    headers = {key.lower(): value for key, value in headers.items()}
    assert path == "/telemetry/v1/traces"
    assert headers["content-type"] == "application/x-protobuf"
    assert headers["x-collector-key"] == "private-collector-key"
    message = ExportTraceServiceRequest.FromString(payload)
    resource = {
        item.key: item.value.string_value for item in message.resource_spans[0].resource.attributes
    }
    assert resource == {
        "service.name": "search-wire-test",
        "service.version": "0.1.0",
        "deployment.environment.name": "test",
    }
    spans = [
        span
        for resource_spans in message.resource_spans
        for scope_spans in resource_spans.scope_spans
        for span in scope_spans.spans
    ]
    assert {span.name for span in spans} == {"POST /internal/v1/search", "search.documents"}
    assert all(span.trace_id.hex() == "0123456789abcdef0123456789abcdef" for span in spans)
    for secret in (
        b"private-query-wire-marker",
        b"private-collector-key",
        b"authorization",
        auth_headers["Authorization"].encode(),
    ):
        assert secret not in payload


def test_opensearch_client_sends_w3c_context_over_http(receiver: Receiver) -> None:
    settings = Settings(opensearch_url=AnyHttpUrl(receiver.url), opensearch_max_retries=0)
    exporter = InMemorySpanExporter()
    telemetry = Telemetry(settings, exporter=exporter)
    app = create_app(settings, telemetry=telemetry)

    @app.get("/dependency")
    async def dependency() -> dict[str, Any]:
        # A real official client/transport/connection against a minimal local HTTP peer.
        backend = create_client(settings)
        try:
            result: dict[str, Any] = await backend.cluster.health()
            return result
        finally:
            await backend.close()

    with TestClient(app) as client:
        response = client.get(
            "/dependency",
            headers={
                "X-Request-ID": "dependency-request",
                "traceparent": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01",
                "baggage": "private-user=secret",
                "Authorization": "Bearer private-caller-token",
            },
        )
        assert response.json() == {"status": "yellow"}
    assert len(receiver.requests) == 1
    path, outgoing, _ = receiver.requests[0]
    outgoing = {key.lower(): value for key, value in outgoing.items()}
    assert path == "/_cluster/health"
    assert outgoing["x-request-id"] == "dependency-request"
    assert outgoing["traceparent"].split("-")[1] == "0123456789abcdef0123456789abcdef"
    assert "baggage" not in outgoing
    assert "authorization" not in outgoing
    backend_span = next(
        span for span in exporter.get_finished_spans() if span.name == "opensearch.health"
    )
    assert outgoing["traceparent"].split("-")[2] == f"{backend_span.context.span_id:016x}"


@pytest.mark.parametrize("disabled", [False, True])
def test_live_server_works_with_disabled_or_unavailable_tracing(
    disabled: bool,
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
) -> None:
    async def exercise() -> None:
        settings = Settings(
            environment="test",
            otel_sdk_disabled=disabled,
            metrics_enabled=not disabled,
            otel_traces_exporter="otlp",
            otel_exporter_otlp_traces_endpoint=AnyHttpUrl("http://127.0.0.1:1/v1/traces"),
            otel_exporter_otlp_traces_timeout=0.1,
        )
        app = create_app(settings)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if task.done():
                            await task
                            raise AssertionError("Server stopped before startup.")
                        await asyncio.sleep(0.01)
                async with httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False
                ) as client:
                    search_payload["authorization_scope"]["allowed_document_ids"] = []
                    assert (await client.get("/health/ready")).status_code == 200
                    assert (
                        await client.post(
                            "/internal/v1/search", json=search_payload, headers=auth_headers
                        )
                    ).status_code == 200
                    if not disabled:
                        await asyncio.to_thread(app.state.telemetry.provider.force_flush)
                        assert (
                            app.state.telemetry.metrics.registry.get_sample_value(
                                "search_telemetry_errors_total",
                                {"component": "export"},
                            )
                            == 1
                        )
                    assert (await client.get("/health/ready")).status_code == 200
                    assert (
                        await client.post(
                            "/internal/v1/search", json=search_payload, headers=auth_headers
                        )
                    ).status_code == 200
            finally:
                server.should_exit = True
                async with asyncio.timeout(5):
                    await task

    asyncio.run(exercise())


@pytest.mark.skipif(
    not os.environ.get("OPENSEARCH_TEST_URL"), reason="OPENSEARCH_TEST_URL is not configured"
)
def test_real_opensearch_use_cases_export_safe_nested_spans_and_metrics(
    monkeypatch: pytest.MonkeyPatch,
    auth_headers: dict[str, str],
    document_payload: dict[str, Any],
    opensearch_test_connection: dict[str, Any],
) -> None:
    monkeypatch.setattr("search_service.app.create_client", create_client)
    settings = Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index=f"test-search08-{uuid4().hex}",
        opensearch_max_retries=0,
        **opensearch_test_connection,
    )
    exporter = InMemorySpanExporter()
    telemetry = Telemetry(settings, exporter=exporter)
    app = create_app(settings, telemetry=telemetry)
    document_payload.update(title="privateocrmarker", content="privateocrmarker")
    path = "/internal/v1/index/documents/123"
    try:
        with TestClient(app, headers=auth_headers) as client:
            assert client.get("/health/ready").status_code == 200
            assert client.put(path, json=document_payload).status_code == 200
            document_payload["source_version"] += 1
            assert client.put(path, json=document_payload).status_code == 200
            query = {
                "query": "privateocrmarker",
                "authorization_scope": {"allowed_document_ids": [123]},
            }
            response = client.post("/internal/v1/search", json=query)
            assert response.json()["pagination"]["total"] == 1
            assert client.delete(path, params={"source_version": 17}).status_code == 204
            assert client.post("/internal/v1/search", json=query).json()["pagination"]["total"] == 0
            scrape = client.get("/metrics")
            assert (
                'search_index_operations_total{operation="upsert",outcome="success"} 2.0'
                in scrape.text
            )
        spans = exporter.get_finished_spans()
        names = {span.name for span in spans}
        assert {
            "search.index.document",
            "search.delete.document",
            "search.documents",
            "opensearch.search",
            "opensearch.get",
            "opensearch.index",
            "opensearch.health",
        } <= names
        query_span = next(span for span in spans if span.name == "opensearch.search")
        assert any(
            parent.name == "search.documents" and query_span.parent == parent.context
            for parent in spans
        )
        assert "privateocrmarker" not in repr([(s.name, s.attributes, s.events) for s in spans])
        assert settings.opensearch_index not in repr([(s.name, s.attributes) for s in spans])
    finally:

        async def cleanup() -> None:
            assert settings.opensearch_index.startswith("test-search08-")
            backend = create_client(settings)
            try:
                await backend.indices.delete(
                    index=settings.opensearch_index, params={"ignore": 404}
                )
            finally:
                await backend.close()

        asyncio.run(cleanup())
