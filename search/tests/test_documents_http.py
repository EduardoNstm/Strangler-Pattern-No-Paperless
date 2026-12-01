from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from search_service.app import create_app
from search_service.application.projections import payload_checksum
from search_service.config import Settings
from search_service.contracts import IndexDocumentRequest, SearchRequest
from search_service.errors import (
    ApplicationError,
    InvalidSearchQuery,
    OperationNotSupported,
    SearchExecutionFailed,
    SearchUnavailable,
)
from search_service.http.documents import get_search_documents

pytestmark = pytest.mark.contract

DOCUMENT_PATH = "/internal/v1/index/documents/123"
SEARCH_PATH = "/internal/v1/search"


def assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert error["code"] == code
    assert error["message"]
    assert error["details"] is None
    assert error["request_id"] == response.headers["X-Request-ID"]


def test_upsert_invokes_port_with_validated_document(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
) -> None:
    response = contract_client.put(DOCUMENT_PATH, json=document_payload)
    assert response.status_code == 200
    assert response.json() == {
        "document_id": 123,
        "source_version": 15,
        "status": "completed",
        "payload_checksum": payload_checksum(
            123, IndexDocumentRequest.model_validate(document_payload)
        ),
        "index_generation": "test-generation-0001",
    }
    application_ports["index"].assert_awaited_once_with(
        123, IndexDocumentRequest.model_validate(document_payload)
    )


def test_empty_ocr_is_valid_over_http(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
) -> None:
    document_payload["content"] = ""
    assert contract_client.put(DOCUMENT_PATH, json=document_payload).status_code == 200
    assert application_ports["index"].await_args is not None
    assert application_ports["index"].await_args.args[1].content == ""


@pytest.mark.parametrize(
    "field",
    [
        "title",
        "content",
        "created_at",
        "modified_at",
        "source_version",
        "correspondent_id",
        "document_type_id",
        "tag_ids",
        "owner_id",
    ],
)
def test_upsert_required_fields(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
    field: str,
) -> None:
    document_payload.pop(field)
    assert_error(contract_client.put(DOCUMENT_PATH, json=document_payload), 422, "VALIDATION_ERROR")
    application_ports["index"].assert_not_awaited()


@pytest.mark.parametrize(
    "method,query",
    [
        ("PUT", "document_id=123"),
        ("PUT", "source_version=15"),
        ("DELETE", "document_id=123&source_version=16"),
        ("DELETE", "source_version=15&source_version=16"),
    ],
)
def test_write_query_rejects_ambiguous_or_extra_parameters(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
    method: str,
    query: str,
) -> None:
    response = contract_client.request(
        method, f"{DOCUMENT_PATH}?{query}", json=document_payload if method == "PUT" else None
    )
    assert_error(response, 422, "INVALID_PARAMETER")
    application_ports["index"].assert_not_awaited()
    application_ports["delete"].assert_not_awaited()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", ""),
        ("title", " \t\n"),
        ("title", 12),
        ("title", None),
        ("content", 12),
        ("content", None),
        ("correspondent_id", "12"),
        ("correspondent_id", True),
        ("correspondent_id", 0),
        ("document_type_id", -1),
        ("owner_id", 5.0),
        ("tag_ids", "1,4"),
        ("tag_ids", [1, "4"]),
        ("tag_ids", [True]),
        ("tag_ids", [0]),
        ("tag_ids", [-1]),
        ("tag_ids", [1.5]),
        ("tag_ids", None),
        ("created_at", "invalid"),
        ("created_at", "2026-11-17"),
        ("created_at", "2026-11-17T12:00:00"),
        ("created_at", 1794916800),
        ("created_at", "1794916800"),
        ("created_at", "2026-02-30T00:00:00Z"),
        ("created_at", "2026-11-17T12:00:00+03:99"),
        ("created_at", "2026-11-17T12:00:00.1234567Z"),
        ("modified_at", None),
        ("modified_at", "2026-11-17T12:00:00+24:00"),
        ("source_version", 0),
        ("source_version", -1),
        ("source_version", "15"),
        ("source_version", 1.5),
        ("source_version", True),
        ("source_version", None),
        ("source_version", 2**63),
        ("owner_id", 2**63),
        ("tag_ids", [2**63]),
        ("document_id", 123),
        ("unknown", "extra"),
    ],
)
def test_invalid_upsert_payloads(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    document_payload[field] = value
    response = contract_client.put(DOCUMENT_PATH, json=document_payload)
    assert_error(response, 422, "VALIDATION_ERROR")
    application_ports["index"].assert_not_awaited()


@pytest.mark.parametrize(
    "document_id", ["0", "-1", "invalid", "1.5", "1.0", "true", "+1", "1e2", str(2**63)]
)
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_invalid_document_ids(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
    document_id: str,
    method: str,
) -> None:
    response = contract_client.request(
        method,
        f"/internal/v1/index/documents/{document_id}",
        params={"source_version": 15},
        json=document_payload if method == "PUT" else None,
    )
    assert_error(response, 422, "INVALID_PARAMETER")
    application_ports["index"].assert_not_awaited()
    application_ports["delete"].assert_not_awaited()


def test_delete_invokes_port_without_body(
    contract_client: TestClient, application_ports: dict[str, AsyncMock]
) -> None:
    response = contract_client.delete(DOCUMENT_PATH, params={"source_version": 16})
    assert response.status_code == 204
    assert response.content == b""
    assert "content-type" not in response.headers
    application_ports["delete"].assert_awaited_once_with(123, 16)


@pytest.mark.parametrize(
    "source_version", [None, "0", "-1", "true", "1.0", "1.5", "", "1e2", "+1", str(2**63)]
)
def test_delete_requires_valid_source_version(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    source_version: str | None,
) -> None:
    params = {} if source_version is None else {"source_version": source_version}
    assert_error(contract_client.delete(DOCUMENT_PATH, params=params), 422, "INVALID_PARAMETER")
    application_ports["delete"].assert_not_awaited()


@pytest.mark.parametrize("path", [DOCUMENT_PATH, SEARCH_PATH])
@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_contract_methods_are_restricted(
    contract_client: TestClient, application_ports: dict[str, AsyncMock], path: str, method: str
) -> None:
    response = contract_client.request(method, path)
    assert_error(response, 405, "METHOD_NOT_ALLOWED")
    assert response.headers["Allow"]
    for port in application_ports.values():
        port.assert_not_awaited()


def test_search_invokes_port_with_validated_query(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    search_payload: dict[str, Any],
) -> None:
    response = contract_client.post(SEARCH_PATH, json=search_payload)
    assert response.status_code == 200
    assert response.json() == {
        "results": [],
        "pagination": {"page": 1, "page_size": 20, "total": 0},
    }
    application_ports["search"].assert_awaited_once_with(
        SearchRequest.model_validate(search_payload)
    )


@pytest.mark.parametrize("query", ["", " ", "\t\n"])
def test_search_requires_text_or_metadata_filters(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    search_payload: dict[str, Any],
    query: str,
) -> None:
    search_payload.update(query=query, filters={})
    assert_error(contract_client.post(SEARCH_PATH, json=search_payload), 422, "VALIDATION_ERROR")
    application_ports["search"].assert_not_awaited()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("query", 12),
        ("query", None),
        ("query", "x" * 4097),
        ("filters", None),
        ("filters", []),
        ("filters", {"owner_ids": [5]}),
        ("filters", {"tag_ids": "1,4"}),
        ("filters", {"tag_ids": [0]}),
        ("filters", {"correspondent_ids": ["12"]}),
        ("filters", {"document_type_ids": [False]}),
        ("filters", {"created_at_from": "2026-01-01"}),
        ("filters", {"created_at_to": 1234567890}),
        (
            "filters",
            {"created_at_from": "2026-12-31T00:00:00Z", "created_at_to": "2026-01-01T00:00:00Z"},
        ),
        ("pagination", None),
        ("pagination", {"page": 0}),
        ("pagination", {"page": -1}),
        ("pagination", {"page": "1"}),
        ("pagination", {"page": True}),
        ("pagination", {"page": 1.5}),
        ("pagination", {"page_size": 0}),
        ("pagination", {"page_size": -1}),
        ("pagination", {"page_size": 101}),
        ("pagination", {"page_size": "20"}),
        ("pagination", {"page_size": True}),
        ("pagination", {"page_size": 20.0}),
        ("pagination", {"limit": 20}),
        ("sort", None),
        ("sort", {"field": "_score"}),
        ("sort", {"direction": "up"}),
        ("sort", {"field": "content"}),
        ("sort", {"direction": 1}),
        ("sort", {"field": "relevance", "missing": "last"}),
        ("authorization_scope", None),
        ("authorization_scope", []),
        ("authorization_scope", {}),
        ("authorization_scope", {"allowed_document_ids": ["123"]}),
        ("authorization_scope", {"allowed_document_ids": [0]}),
        ("authorization_scope", {"allowed_document_ids": [True]}),
        ("authorization_scope", {"allowed_document_ids": "all"}),
        ("authorization_scope", {"allowed_document_ids": [], "user_id": 1}),
        ("unknown", "extra"),
    ],
)
def test_invalid_search_payloads(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    search_payload: dict[str, Any],
    field: str,
    value: Any,
) -> None:
    search_payload[field] = value
    assert_error(contract_client.post(SEARCH_PATH, json=search_payload), 422, "VALIDATION_ERROR")
    application_ports["search"].assert_not_awaited()


@pytest.mark.parametrize("field", ["query", "authorization_scope"])
def test_search_required_fields(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    search_payload: dict[str, Any],
    field: str,
) -> None:
    search_payload.pop(field)
    assert_error(contract_client.post(SEARCH_PATH, json=search_payload), 422, "VALIDATION_ERROR")
    application_ports["search"].assert_not_awaited()


def test_filter_only_search_and_pagination_boundary(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    search_payload: dict[str, Any],
) -> None:
    search_payload.update(query="", pagination={"page": 2, "page_size": 100})
    assert contract_client.post(SEARCH_PATH, json=search_payload).status_code == 200
    assert application_ports["search"].await_args is not None
    query = application_ports["search"].await_args.args[0]
    assert query.query == ""
    assert query.pagination.page == 2
    assert query.pagination.page_size == 100


@pytest.mark.parametrize(
    "field", ["relevance", "document_id", "title", "created_at", "modified_at"]
)
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_supported_sort_options(
    contract_client: TestClient, search_payload: dict[str, Any], field: str, direction: str
) -> None:
    search_payload["sort"] = {"field": field, "direction": direction}
    assert contract_client.post(SEARCH_PATH, json=search_payload).status_code == 200


@pytest.mark.parametrize("method,path", [("PUT", DOCUMENT_PATH), ("POST", SEARCH_PATH)])
@pytest.mark.parametrize("content", [b'{"private-value":', b"[]", b'"private-value"', b"null", b""])
def test_invalid_json_bodies_are_standardized(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    method: str,
    path: str,
    content: bytes,
) -> None:
    response = contract_client.request(
        method, path, content=content, headers={"Content-Type": "application/json"}
    )
    assert_error(response, 422, "INVALID_PAYLOAD")
    assert "private-value" not in response.text
    for port in application_ports.values():
        port.assert_not_awaited()


def test_defaults_never_report_unconfirmed_writes_or_failed_search_as_success(
    client: TestClient, document_payload: dict[str, Any], search_payload: dict[str, Any]
) -> None:
    assert_error(client.put(DOCUMENT_PATH, json=document_payload), 503, "SEARCH_UNAVAILABLE")
    assert_error(
        client.delete(DOCUMENT_PATH, params={"source_version": 16}), 503, "SEARCH_UNAVAILABLE"
    )
    response = client.post(SEARCH_PATH, json=search_payload)
    assert_error(response, 503, "SEARCH_UNAVAILABLE")
    assert "results" not in response.json()
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 200


@pytest.mark.parametrize(
    "error",
    [
        SearchUnavailable(),
        OperationNotSupported("The operation is not supported."),
        InvalidSearchQuery("The query could not be executed."),
        SearchExecutionFailed(),
    ],
)
def test_application_failures_are_propagated(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    search_payload: dict[str, Any],
    error: ApplicationError,
) -> None:
    application_ports["search"].side_effect = error
    assert_error(
        contract_client.post(SEARCH_PATH, json=search_payload), error.status_code, error.code
    )


@pytest.mark.parametrize("port", ["index", "search"])
def test_invalid_application_output_is_a_safe_contract_error(
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    port: str,
) -> None:
    application_ports[port].return_value = {"private-value": "invalid output"}
    response = (
        contract_client.put(DOCUMENT_PATH, json=document_payload)
        if port == "index"
        else contract_client.post(SEARCH_PATH, json=search_payload)
    )
    assert_error(response, 500, "CONTRACT_VALIDATION_ERROR")
    assert "private-value" not in response.text + caplog.text


def test_ports_can_be_injected_per_application(
    search_payload: dict[str, Any], auth_headers: dict[str, str]
) -> None:
    first_port = AsyncMock(side_effect=SearchUnavailable())
    second_port = AsyncMock(side_effect=OperationNotSupported("Custom use case unavailable."))
    first = create_app(Settings(environment="test"), search_documents=first_port)
    second = create_app(Settings(environment="test"), search_documents=second_port)
    with (
        TestClient(first, headers=auth_headers) as first_client,
        TestClient(second, headers=auth_headers) as second_client,
    ):
        assert first_client.post(SEARCH_PATH, json=search_payload).status_code == 503
        assert second_client.post(SEARCH_PATH, json=search_payload).status_code == 501
    first_port.assert_awaited_once()
    second_port.assert_awaited_once()


def test_fastapi_dependency_overrides_can_replace_ports(
    app: FastAPI, search_payload: dict[str, Any], auth_headers: dict[str, str]
) -> None:
    port = AsyncMock(side_effect=SearchUnavailable())
    app.dependency_overrides[get_search_documents] = lambda: port
    with TestClient(app, headers=auth_headers) as client:
        assert_error(client.post(SEARCH_PATH, json=search_payload), 503, "SEARCH_UNAVAILABLE")
    port.assert_awaited_once()
