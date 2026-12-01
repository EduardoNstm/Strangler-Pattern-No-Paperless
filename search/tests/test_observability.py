"""SEARCH-08: correlation, privacy, bounded metrics and failure isolation without collectors."""

import asyncio
import io
import json
import logging
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opensearchpy import AsyncTransport, ConnectionTimeout, NotFoundError, TransportError
from opensearchpy import ConnectionError as BackendConnectionError
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode
from prometheus_client import generate_latest
from pydantic import ValidationError

from search_service.app import create_app
from search_service.config import Settings
from search_service.contracts import IndexDocumentResponse, SearchRequest, SearchResponse
from search_service.errors import InvalidSearchQuery, SearchUnavailable, VersionConflict
from search_service.infrastructure.opensearch.transport import ObservedAsyncTransport
from search_service.logging import RequestIdFilter, StructuredFormatter, request_id_context
from search_service.telemetry import Telemetry, current_telemetry, inject_context

DOCUMENT_PATH = "/internal/v1/index/documents/123"
DOCUMENT_ROUTE = "/internal/v1/index/documents/{document_id}"
SEARCH_PATH = "/internal/v1/search"
TRACE_ID = "0123456789abcdef0123456789abcdef"
PARENT_ID = "0123456789abcdef"


@pytest.fixture
def observed() -> tuple[FastAPI, Telemetry, InMemorySpanExporter]:
    settings = Settings(environment="test")
    exporter = InMemorySpanExporter()
    telemetry = Telemetry(settings, exporter=exporter)
    return create_app(settings, telemetry=telemetry), telemetry, exporter


@pytest.fixture
def structured_logs() -> Iterator[io.StringIO]:
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(StructuredFormatter(environment="test"))
    handler.addFilter(RequestIdFilter())
    target = logging.getLogger("search_service")
    old_level = target.level
    target.setLevel(logging.INFO)
    target.addHandler(handler)
    try:
        yield output
    finally:
        target.removeHandler(handler)
        target.setLevel(old_level)


def test_structured_logs_are_correlated_and_allowlisted() -> None:
    telemetry = Telemetry(Settings(environment="test"))
    token = request_id_context.set("request-123")
    try:
        with telemetry.span("logging.test") as span:
            record = logging.makeLogRecord(
                {
                    "name": "search_service.test",
                    "levelname": "INFO",
                    "msg": "Operation completed",
                    "operation": "search.documents",
                    "status": "success",
                    "duration_ms": 12.3,
                    "authorization": "Bearer secret",
                    "ocr": "private OCR",
                    "payload": "secret",
                    "error_code": None,
                }
            )
            # Even exc_info must never cause automatic exception/traceback serialization.
            try:
                raise RuntimeError("private OCR and password")
            except RuntimeError:
                record.exc_info = sys.exc_info()
            data = json.loads(StructuredFormatter(environment="test").format(record))
            assert data["trace_id"] == trace.format_trace_id(span.get_span_context().trace_id)
            assert data["span_id"] == trace.format_span_id(span.get_span_context().span_id)
        assert data["request_id"] == "request-123"
        assert data["service"] == "search-service"
        assert data["environment"] == "test"
        assert data["operation"] == "search.documents"
        assert data["duration_ms"] == 12.3
        assert data["timestamp"].endswith("+00:00")
        assert "secret" not in json.dumps(data)
        assert "private OCR" not in json.dumps(data)
        assert "error_code" not in data
        text = StructuredFormatter(log_format="text").format(record)
        assert 'request_id="request-123"' in text
    finally:
        request_id_context.reset(token)
        asyncio.run(telemetry.shutdown())


def test_http_and_use_case_spans_metrics_logs_and_privacy(
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
    auth_headers: dict[str, str],
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
    opensearch_client: MagicMock,
    structured_logs: io.StringIO,
) -> None:
    app, telemetry, exporter = observed
    opensearch_client.get.side_effect = NotFoundError(404, "missing", {"found": False})
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    search_payload["query"] = "sensitive-query-marker"
    document_payload["content"] = "sensitive-ocr-marker"
    with TestClient(app, headers=auth_headers) as client:
        headers = {
            "X-Request-ID": "business-request",
            "traceparent": f"00-{TRACE_ID}-{PARENT_ID}-01",
        }
        assert client.put(DOCUMENT_PATH, json=document_payload, headers=headers).status_code == 200
        assert client.post(SEARCH_PATH, json=search_payload, headers=headers).status_code == 200
        assert (
            client.delete(DOCUMENT_PATH + "?source_version=16", headers=headers).status_code == 204
        )
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 200
        scrape = client.get("/metrics")
        assert scrape.status_code == 200
        assert "text/plain" in scrape.headers["content-type"]
    spans = exporter.get_finished_spans()
    for operation in ("search.index.document", "search.documents", "search.delete.document"):
        span = next(span for span in spans if span.name == operation)
        assert span.context is not None and trace.format_trace_id(span.context.trace_id) == TRACE_ID
        parent = next(
            http
            for http in spans
            if http.context is not None
            and span.parent is not None
            and http.context.span_id == span.parent.span_id
        )
        assert parent.kind == SpanKind.SERVER
        assert parent.parent is not None and parent.parent.span_id == int(PARENT_ID, 16)
        assert parent.attributes is not None
        assert parent.attributes["http.response.status_code"] in {200, 204}
    http_spans = [span for span in spans if span.kind == SpanKind.SERVER]
    assert len(http_spans) == 6  # No duplicate framework/server spans.
    assert any(span.name == f"PUT {DOCUMENT_ROUTE}" for span in http_spans)
    assert telemetry.metrics is not None
    registry = telemetry.metrics.registry
    assert (
        registry.get_sample_value(
            "search_queries_total", {"outcome": "success", "has_filters": "true"}
        )
        == 1
    )
    assert (
        registry.get_sample_value(
            "search_index_operations_total", {"operation": "upsert", "outcome": "success"}
        )
        == 1
    )
    assert registry.get_sample_value("search_delete_operations_total", {"outcome": "success"}) == 1
    assert (
        registry.get_sample_value(
            "search_query_duration_seconds_count", {"outcome": "success", "has_filters": "true"}
        )
        == 1
    )
    assert registry.get_sample_value("search_http_requests_in_progress") == 0
    assert registry.get_sample_value("search_backend_available") == 1
    # Existing business calls only. Observability never replays a search or a write.
    assert opensearch_client.index.await_count == 2
    opensearch_client.search.assert_not_awaited()
    logs = [json.loads(line) for line in structured_logs.getvalue().splitlines()]
    request_logs = [row for row in logs if row.get("request_id") == "business-request"]
    assert len(request_logs) == 6
    assert all(row["trace_id"] == TRACE_ID for row in request_logs)
    assert all(row["environment"] == "test" for row in request_logs)
    assert not any(
        row.get("http_route") in {"/health/live", "/health/ready", "/metrics"} for row in logs
    )
    exported = repr([(span.name, span.attributes, span.events) for span in spans])
    all_telemetry = structured_logs.getvalue() + exported + scrape.text
    for secret in (
        "sensitive-query-marker",
        "sensitive-ocr-marker",
        auth_headers["Authorization"],
        "allowed_document_ids",
        "source_version=16",
        DOCUMENT_PATH,
    ):
        assert secret not in all_telemetry
    assert request_id_context.get() == "-"
    assert current_telemetry.get() is None


@pytest.mark.parametrize(
    "failure", [SearchUnavailable(), VersionConflict(), RuntimeError("secret-query")]
)
def test_failures_are_safe_and_counted_once(
    failure: Exception,
    auth_headers: dict[str, str],
    document_payload: dict[str, Any],
    structured_logs: io.StringIO,
) -> None:
    async def failing_index(document_id: int, document: Any) -> IndexDocumentResponse:
        raise failure

    settings = Settings(environment="test")
    exporter = InMemorySpanExporter()
    telemetry = Telemetry(settings, exporter=exporter)
    app = create_app(settings, index_document=failing_index, telemetry=telemetry)
    with TestClient(app, headers=auth_headers) as client:
        response = client.put(
            DOCUMENT_PATH, json=document_payload, headers={"X-Request-ID": "failed-request"}
        )
    expected = (
        failure.status_code if isinstance(failure, SearchUnavailable | VersionConflict) else 500
    )
    assert response.status_code == expected
    spans = exporter.get_finished_spans()
    use_case = next(span for span in spans if span.name == "search.index.document")
    server = next(span for span in spans if span.kind == SpanKind.SERVER)
    assert use_case.status.status_code == StatusCode.ERROR
    if expected >= 500:
        assert server.status.status_code == StatusCode.ERROR
    else:
        assert server.status.status_code == StatusCode.UNSET
    assert all(event.name != "exception" for span in spans for event in span.events)
    assert telemetry.metrics is not None
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_index_operations_total", {"operation": "upsert", "outcome": "failure"}
        )
        == 1
    )
    assert (
        "secret-query"
        not in repr([(s.attributes, s.events) for s in spans]) + structured_logs.getvalue()
    )
    if expected == 500:
        errors = [
            json.loads(row)
            for row in structured_logs.getvalue().splitlines()
            if json.loads(row)["level"] == "ERROR"
        ]
        assert len(errors) == 1
        assert errors[0]["request_id"] == "failed-request"
        assert errors[0]["trace_id"]


def test_rejected_requests_do_not_count_as_executed_operations(
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
    auth_headers: dict[str, str],
    service_credentials: dict[str, Any],
) -> None:
    app, telemetry, exporter = observed
    with TestClient(app) as client:
        assert (
            client.delete(
                DOCUMENT_PATH + "?source_version=16",
                headers={"traceparent": f"00-{TRACE_ID}-{PARENT_ID}-01"},
            ).status_code
            == 401
        )
        reader = {
            "Authorization": "Bearer " + service_credentials["reader"].token.get_secret_value()
        }
        assert (
            client.delete(DOCUMENT_PATH + "?source_version=16", headers=reader).status_code == 403
        )
        assert client.put(DOCUMENT_PATH, json={}, headers=auth_headers).status_code == 422
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers=auth_headers).status_code == 200
    assert telemetry.metrics is not None
    assert not any(span.name.startswith("search.") for span in exporter.get_finished_spans())
    assert not any(
        sample.name == "search_delete_operations_total"
        for metric in telemetry.metrics.registry.collect()
        for sample in metric.samples
    )


@pytest.mark.parametrize(
    "trace_header", [None, "invalid", "00-" + "0" * 32 + "-" + PARENT_ID + "-01"]
)
def test_missing_or_invalid_trace_context_creates_new_root(
    trace_header: str | None,
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
) -> None:
    app, _, exporter = observed
    headers = {"traceparent": trace_header} if trace_header else {}
    with TestClient(app) as client:
        assert client.get("/health/live", headers=headers).status_code == 200
    span = exporter.get_finished_spans()[0]
    assert span.parent is None
    assert span.context is not None and span.context.is_valid


def test_concurrent_requests_preserve_isolated_trace_and_request_context(
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
) -> None:
    app, _, exporter = observed

    @app.get("/context")
    async def context() -> dict[str, str]:
        await asyncio.sleep(0)
        outgoing: dict[str, str] = {}
        inject_context(outgoing)
        return outgoing

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test"
            ) as client:
                responses = await asyncio.gather(
                    *[
                        client.get(
                            "/context",
                            headers={
                                "X-Request-ID": f"concurrent-{i}",
                                "traceparent": f"00-{i:032x}-{PARENT_ID}-01",
                            },
                        )
                        for i in range(1, 9)
                    ]
                )
            for i, response in enumerate(responses, 1):
                assert response.json()["X-Request-ID"] == f"concurrent-{i}"
                assert response.json()["traceparent"].split("-")[1] == f"{i:032x}"
        assert current_telemetry.get() is None
        assert request_id_context.get() == "-"

    asyncio.run(exercise())
    assert len(exporter.get_finished_spans()) == 8


@pytest.mark.parametrize(("tracing", "metrics"), [(False, False), (False, True), (True, False)])
def test_disabled_observability_keeps_business_and_health_working(
    tracing: bool,
    metrics: bool,
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
) -> None:
    settings = Settings(environment="test", otel_sdk_disabled=not tracing, metrics_enabled=metrics)
    exporter = InMemorySpanExporter()
    telemetry = Telemetry(settings, exporter=exporter)
    app = create_app(settings, telemetry=telemetry)
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    with TestClient(app, headers=auth_headers) as client:
        assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
        assert client.get("/health/ready").status_code == 200
        assert client.get("/metrics").status_code == (200 if metrics else 404)
    assert bool(exporter.get_finished_spans()) == tracing
    assert (telemetry.metrics is not None) == metrics


@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (ConnectionTimeout("N/A", "secret-payload"), "timeout"),
        (BackendConnectionError("N/A", "secret-payload"), "connection"),
        (TransportError(500, "secret-payload"), "backend_failure"),
    ],
)
def test_backend_spans_propagate_context_and_sanitize_failures(
    failure: Exception,
    category: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = AsyncMock(side_effect=failure)
    monkeypatch.setattr(AsyncTransport, "perform_request", original)
    telemetry = Telemetry(Settings(environment="test"), exporter=InMemorySpanExporter())
    telemetry.start()

    async def exercise() -> None:
        token = current_telemetry.set(telemetry)
        request_token = request_id_context.set("backend-request")
        transport = ObservedAsyncTransport(hosts=[{"host": "localhost", "port": 9200}])
        try:
            with telemetry.operation("search.documents"):
                with pytest.raises(type(failure)):
                    await transport.perform_request(
                        "POST", "/private-index/_search", body=b"secret-payload"
                    )
                outgoing = original.call_args.kwargs["headers"]
                assert outgoing["X-Request-ID"] == "backend-request"
                assert outgoing["traceparent"].startswith("00-")
                assert "baggage" not in outgoing
        finally:
            await transport.close()
            request_id_context.reset(request_token)
            current_telemetry.reset(token)
            await telemetry.shutdown()

    asyncio.run(exercise())
    assert telemetry.metrics is not None
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_backend_errors_total", {"operation": "opensearch.search", "category": category}
        )
        == 1
    )
    assert isinstance(telemetry.exporter, InMemorySpanExporter)
    spans = telemetry.exporter.get_finished_spans()
    backend = next(span for span in spans if span.kind == SpanKind.CLIENT)
    assert backend.attributes is not None and backend.attributes["error.type"] == category
    assert backend.status.status_code == StatusCode.ERROR
    assert backend.parent is not None and backend.parent.span_id == spans[1].context.span_id
    assert "secret-payload" not in repr([(s.attributes, s.events) for s in spans])
    assert "private-index" not in repr([(s.name, s.attributes) for s in spans])


class FailingExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        raise RuntimeError("secret-exporter-url-token")

    def shutdown(self) -> None:
        pass


def test_batch_export_failure_does_not_break_business(
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
    structured_logs: io.StringIO,
) -> None:
    settings = Settings(environment="test")
    telemetry = Telemetry(settings, exporter=FailingExporter())
    app = create_app(settings, telemetry=telemetry)
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    with TestClient(app, headers=auth_headers) as client:
        assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
        assert telemetry.provider is not None
        telemetry.provider.force_flush()
        assert client.get("/health/ready").status_code == 200
        assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
    assert telemetry.metrics is not None
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_telemetry_errors_total", {"component": "export"}
        )
        == 2
    )
    assert "secret-exporter-url-token" not in structured_logs.getvalue()
    assert structured_logs.getvalue().count("Telemetry component failed") == 1  # Rate limited.


def test_shutdown_is_bounded_even_for_a_stuck_exporter() -> None:
    released = Event()
    finished = Event()

    class StuckExporter(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            released.wait(5)
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            finished.set()

    telemetry = Telemetry(Settings(shutdown_timeout_seconds=1), exporter=StuckExporter())
    telemetry.start()
    with telemetry.span("test"):
        pass
    started = perf_counter()
    try:
        asyncio.run(telemetry.shutdown())
        assert perf_counter() - started < 1.8
    finally:
        released.set()
        assert finished.wait(2)


def test_instrumentation_failures_do_not_change_search_response(
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
    monkeypatch: pytest.MonkeyPatch,
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
) -> None:
    app, telemetry, _ = observed
    assert telemetry.metrics is not None
    monkeypatch.setattr(
        telemetry.tracer, "start_span", MagicMock(side_effect=RuntimeError("secret"))
    )
    monkeypatch.setattr(
        telemetry.metrics.queries, "labels", MagicMock(side_effect=RuntimeError("secret"))
    )
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    with TestClient(app, headers=auth_headers) as client:
        assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_telemetry_errors_total", {"component": "tracing"}
        )
        == 2
    )
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_telemetry_errors_total", {"component": "metrics"}
        )
        == 1
    )


def test_labels_and_unknown_routes_have_bounded_cardinality(
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
    auth_headers: dict[str, str],
) -> None:
    app, telemetry, exporter = observed
    with TestClient(app, headers=auth_headers) as client:
        for document_id in range(12345, 12355):
            assert client.get(f"/unknown/{document_id}?token=secret").status_code == 404
            assert (
                client.put(f"/internal/v1/index/documents/{document_id}", json={}).status_code
                == 422
            )
        assert client.request("ARBITRARY-METHOD", "/unknown").status_code == 404
    assert telemetry.metrics is not None
    samples = [
        sample for metric in telemetry.metrics.registry.collect() for sample in metric.samples
    ]
    allowed = {
        "method",
        "route",
        "status_class",
        "outcome",
        "has_filters",
        "operation",
        "category",
        "component",
        "le",
    }
    assert all(set(sample.labels) <= allowed for sample in samples)
    http_samples = [sample for sample in samples if sample.name == "search_http_requests_total"]
    assert {sample.labels["route"] for sample in http_samples} == {"unmatched", DOCUMENT_ROUTE}
    assert {sample.labels["method"] for sample in http_samples} == {"GET", "PUT", "OTHER"}
    assert "12345" not in generate_latest(telemetry.metrics.registry).decode()
    assert "secret" not in repr(
        [(span.name, span.attributes) for span in exporter.get_finished_spans()]
    )


def test_official_environment_settings_and_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("SEARCH_LOG_FORMAT=text\nOTEL_SDK_DISABLED=true\n", encoding="utf-8")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "search-telemetry")
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318/prefix")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "parentbased_traceidratio")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0.25")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=secret-token")
    settings = Settings()
    assert settings.otel_service_name == "search-telemetry"
    assert settings.log_format == "text"
    assert settings.otel_sdk_disabled is True
    assert settings.otel_traces_exporter == "otlp"
    assert settings.otel_traces_sampler_arg == 0.25
    assert "secret-token" not in repr(settings)
    assert settings.otel_exporter_otlp_headers is not None
    assert settings.otel_exporter_otlp_headers.get_secret_value() == "authorization=secret-token"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OTEL_TRACES_SAMPLER_ARG", "1.5"),
        ("OTEL_TRACES_SAMPLER_ARG", "nan"),
        ("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc"),
        ("OTEL_EXPORTER_OTLP_TIMEOUT", "0"),
        ("OTEL_EXPORTER_OTLP_ENDPOINT", "http://user:secret@collector:4318"),
    ],
)
def test_invalid_observability_configuration_is_rejected(
    name: str,
    value: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_unsampled_remote_context_is_propagated_without_export(
    observed: tuple[FastAPI, Telemetry, InMemorySpanExporter],
) -> None:
    app, _, exporter = observed

    @app.get("/unsampled")
    async def unsampled() -> dict[str, str]:
        outgoing: dict[str, str] = {}
        inject_context(outgoing)
        return outgoing

    with TestClient(app) as client:
        response = client.get(
            "/unsampled", headers={"traceparent": f"00-{TRACE_ID}-{PARENT_ID}-00"}
        )
        assert response.json()["traceparent"].endswith("-00")
        assert TRACE_ID in response.json()["traceparent"]
    assert exporter.get_finished_spans() == ()


def test_failed_search_and_delete_have_their_own_metrics(
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
) -> None:
    async def failing_search(query: SearchRequest) -> SearchResponse:
        raise InvalidSearchQuery("Unsupported query")

    async def failing_delete(document_id: int, source_version: int) -> None:
        raise SearchUnavailable()

    app = create_app(
        Settings(environment="test"),
        search_documents=failing_search,
        delete_document=failing_delete,
    )
    with TestClient(app, headers=auth_headers) as client:
        assert client.post(SEARCH_PATH, json=search_payload).status_code == 422
        assert client.delete(DOCUMENT_PATH + "?source_version=16").status_code == 503
    telemetry = app.state.telemetry
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_query_errors_total", {"category": "INVALID_SEARCH_QUERY"}
        )
        == 1
    )
    assert (
        telemetry.metrics.registry.get_sample_value(
            "search_delete_errors_total", {"category": "SEARCH_UNAVAILABLE"}
        )
        == 1
    )


def test_production_logging_suppresses_raw_dependency_payloads() -> None:
    script = """
import logging
from search_service.logging import configure_logging
configure_logging('DEBUG', environment='test')
for name in ('opensearch', 'opensearchpy.trace', 'opentelemetry', 'urllib3', 'httpx', 'aiohttp'):
    logging.getLogger(name).error('private-dependency-payload token=secret')
logging.getLogger('search_service.test').info('Safe operational event', extra={'payload': 'secret'})
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=10
    )
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(records) == 1
    assert records[0]["message"] == "Safe operational event"
    assert records[0]["environment"] == "test"
    assert "secret" not in result.stdout + result.stderr


def test_exporting_in_background_does_not_block_requests(
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporting, release = Event(), Event()

    class BlockingExporter(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            exporting.set()
            release.wait(5)
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

    monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "1")
    settings = Settings(environment="test")
    telemetry = Telemetry(settings, exporter=BlockingExporter())
    app = create_app(settings, telemetry=telemetry)
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    with TestClient(app, headers=auth_headers) as client:
        try:
            assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
            assert exporting.wait(2)
            assert not release.is_set()
            # The exporter is still blocked while a second business operation completes.
            assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
            assert client.get("/health/ready").status_code == 200
        finally:
            release.set()


@pytest.mark.parametrize("component", ["Metrics", "TracerProvider"])
def test_initialization_failure_is_isolated_from_the_api(
    component: str,
    auth_headers: dict[str, str],
    search_payload: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    structured_logs: io.StringIO,
) -> None:
    monkeypatch.setattr(
        "search_service.telemetry." + component,
        MagicMock(side_effect=RuntimeError("secret-initialization-details")),
    )
    app = create_app(Settings(environment="test"))
    search_payload["authorization_scope"]["allowed_document_ids"] = []
    with TestClient(app, headers=auth_headers) as client:
        assert client.get("/health/ready").status_code == 200
        assert client.post(SEARCH_PATH, json=search_payload).status_code == 200
        assert client.get("/metrics").status_code == (503 if component == "Metrics" else 200)
    assert "Telemetry component failed" in structured_logs.getvalue()
    assert "secret-initialization-details" not in structured_logs.getvalue()
