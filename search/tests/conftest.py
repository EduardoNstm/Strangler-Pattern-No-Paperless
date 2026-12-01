import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from search_service.app import create_app
from search_service.application.documents import DeleteDocument, IndexDocument, SearchDocuments
from search_service.application.projections import payload_checksum
from search_service.config import Settings
from search_service.contracts import (
    IndexDocumentRequest,
    IndexDocumentResponse,
    ResultPagination,
    SearchResponse,
)
from search_service.infrastructure.opensearch.schema import index_definition
from search_service.security import ServiceCredential, ServicePermission


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("OPENSEARCH_REQUIRED") != "1":
        return
    if not os.environ.get("OPENSEARCH_TEST_URL"):
        raise pytest.UsageError("Required OpenSearch integration backend is missing.")
    if config.option.markexpr == "integration" and not any(
        item.get_closest_marker("engine_restart") for item in items
    ):
        raise pytest.UsageError("Required engine restart tests were not collected.")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if os.environ.get("OPENSEARCH_REQUIRED") == "1" and report.skipped:
        report.outcome = "failed"
        report.longrepr = "Required integration run cannot skip selected tests."


@pytest.fixture(scope="session")
def opensearch_test_connection() -> dict[str, Any]:
    """Explicit disposable-cluster credentials also work for module-scoped fixtures."""
    return {
        f"opensearch_{name}": os.environ[f"OPENSEARCH_TEST_{name.upper()}"]
        for name in ("username", "password", "ca_certs")
        if os.environ.get(f"OPENSEARCH_TEST_{name.upper()}")
    }


@pytest.fixture(scope="session")
def service_credentials() -> dict[str, ServiceCredential]:
    return {
        name: ServiceCredential(token=secrets.token_urlsafe(32), permissions=permissions)
        for name, permissions in {
            "paperless": frozenset(ServicePermission),
            "reader": frozenset({ServicePermission.READ}),
            "indexer": frozenset({ServicePermission.INDEX}),
            "deleter": frozenset({ServicePermission.DELETE}),
            "disabled": frozenset(),
        }.items()
    }


@pytest.fixture
def auth_headers(service_credentials: dict[str, ServiceCredential]) -> dict[str, str]:
    return {"Authorization": f"Bearer {service_credentials['paperless'].token.get_secret_value()}"}


@pytest.fixture(autouse=True)
def opensearch_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Unit/HTTP tests never require a local cluster. Integration tests opt into a real client."""
    from opensearchpy import ConnectionError

    index = "search-documents-v1"
    alias = f"{index}-active"
    definition = index_definition(alias)
    definition["settings"]["index"]["uuid"] = "test-generation-0001"
    definition["settings"]["index"]["translog"] = {"durability": "request"}
    client = MagicMock()
    client.indices.get = AsyncMock(return_value={index: definition})
    client.indices.get_alias = AsyncMock(return_value={index: {"aliases": definition["aliases"]}})
    client.indices.create = AsyncMock(return_value={"acknowledged": True})
    client.cluster.health = AsyncMock(return_value={"status": "yellow", "timed_out": False})
    client.cluster.state = AsyncMock(return_value={"blocks": {}})
    client.get = AsyncMock(side_effect=ConnectionError("N/A", "connection failed"))
    client.search = AsyncMock(side_effect=ConnectionError("N/A", "connection failed"))
    client.index = AsyncMock(
        return_value={
            "_index": index,
            "_id": "123",
            "result": "updated",
            "_shards": {"successful": 1, "failed": 0},
        }
    )
    client.close = AsyncMock()
    monkeypatch.setattr("search_service.app.create_client", lambda settings: client)
    return client


@pytest.fixture(autouse=True)
def isolated_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    service_credentials: dict[str, ServiceCredential],
) -> None:
    for name in os.environ:
        if name.upper().startswith(("SEARCH_", "OTEL_")):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "SEARCH_SERVICE_CREDENTIALS",
        json.dumps(
            {
                name: {
                    "token": entry.token.get_secret_value(),
                    "permissions": list(entry.permissions),
                }
                for name, entry in service_credentials.items()
            }
        ),
    )


@pytest.fixture
def app() -> FastAPI:
    return create_app(Settings(environment="test"))


@pytest.fixture
def client(app: FastAPI, auth_headers: dict[str, str]) -> Iterator[TestClient]:
    with TestClient(app, headers=auth_headers) as test_client:
        yield test_client


@pytest.fixture
def document_payload() -> dict[str, Any]:
    return {
        "title": "Contrato de prestação de serviços",
        "content": "Texto extraído pelo mecanismo OCR",
        "created_at": "2026-11-17T12:00:00Z",
        "modified_at": "2026-11-17T12:05:00Z",
        "correspondent_id": 12,
        "document_type_id": 3,
        "tag_ids": [1, 4, 7],
        "owner_id": 5,
        "source_version": 15,
    }


@pytest.fixture
def search_payload() -> dict[str, Any]:
    return {
        "query": "contrato",
        "filters": {
            "correspondent_ids": [12],
            "document_type_ids": [3],
            "tag_ids": [1, 4],
            "created_at_from": "2026-01-01T00:00:00Z",
            "created_at_to": "2026-12-31T23:59:59Z",
        },
        "sort": {"field": "relevance", "direction": "desc"},
        "pagination": {"page": 1, "page_size": 20},
        "authorization_scope": {"allowed_document_ids": [123, 124, 125]},
    }


@pytest.fixture
def application_ports(app: FastAPI, document_payload: dict[str, Any]) -> dict[str, AsyncMock]:
    ports = {
        "index": AsyncMock(
            spec=IndexDocument,
            return_value=IndexDocumentResponse(
                document_id=123,
                source_version=document_payload["source_version"],
                status="completed",
                payload_checksum=payload_checksum(
                    123, IndexDocumentRequest.model_validate(document_payload)
                ),
                index_generation="test-generation-0001",
            ),
        ),
        "delete": AsyncMock(spec=DeleteDocument, return_value=None),
        "search": AsyncMock(
            spec=SearchDocuments,
            return_value=SearchResponse(
                results=[], pagination=ResultPagination(page=1, page_size=20, total=0)
            ),
        ),
    }
    app.state.index_document = ports["index"]
    app.state.delete_document = ports["delete"]
    app.state.search_documents = ports["search"]
    return ports


@pytest.fixture
def contract_client(
    app: FastAPI, application_ports: dict[str, AsyncMock], auth_headers: dict[str, str]
) -> Iterator[TestClient]:
    with TestClient(app, headers=auth_headers) as test_client:
        yield test_client
