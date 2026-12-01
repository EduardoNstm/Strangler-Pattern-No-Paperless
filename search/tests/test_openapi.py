import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openapi_schema_validator import OAS31Validator
from openapi_spec_validator import validate

pytestmark = pytest.mark.contract

DOCUMENT_PATH = "/internal/v1/index/documents/{document_id}"
SEARCH_PATH = "/internal/v1/search"


def validate_schema_value(spec: dict[str, Any], schema: dict[str, Any], value: Any) -> None:
    OAS31Validator(
        {**schema, "components": spec["components"]},
        format_checker=OAS31Validator.FORMAT_CHECKER,
    ).validate(value)


def assert_documented_response(
    spec: dict[str, Any], path: str, method: str, response: httpx.Response
) -> None:
    documented = spec["paths"][path][method]["responses"][str(response.status_code)]
    if response.content:
        assert response.headers["content-type"] == "application/json"
        validate_schema_value(
            spec, documented["content"]["application/json"]["schema"], response.json()
        )
    else:
        assert "content" not in documented
    assert response.headers["X-Request-ID"]


def test_generated_openapi_is_valid_and_served_internally(app: FastAPI, client: TestClient) -> None:
    spec = app.openapi()
    published = json.loads((Path(__file__).parents[1] / "openapi.json").read_text(encoding="utf-8"))
    assert spec == published
    validate({key: value for key, value in spec.items()})
    response = client.get("/internal/v1/openapi.json")
    assert response.status_code == 200
    assert response.json() == spec
    assert spec["openapi"].startswith("3.1.")
    assert set(spec["paths"]) == {
        DOCUMENT_PATH,
        SEARCH_PATH,
        "/internal/v1/capabilities",
        "/internal/v1/suggest",
        "/internal/v1/similar",
        "/internal/v1/index/inventory",
        "/internal/v1/index/rebuilds/status",
        "/internal/v1/index/rebuilds/recover",
        "/internal/v1/index/rebuilds",
        "/internal/v1/index/rebuilds/{generation}/documents",
        "/internal/v1/index/rebuilds/{generation}/verify",
        "/internal/v1/index/rebuilds/{generation}/activate",
        "/health/live",
        "/health/ready",
    }
    assert set(spec["paths"][DOCUMENT_PATH]) == {"put", "delete"}
    assert set(spec["paths"][SEARCH_PATH]) == {"post"}
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_operations_parameters_and_error_models(app: FastAPI) -> None:
    spec = app.openapi()
    for path, method, operation_id, success in [
        (DOCUMENT_PATH, "put", "index_document", "200"),
        (DOCUMENT_PATH, "delete", "delete_document", "204"),
        (SEARCH_PATH, "post", "search_documents", "200"),
        ("/internal/v1/capabilities", "get", "get_capabilities", "200"),
    ]:
        operation = spec["paths"][path][method]
        assert operation["operationId"] == operation_id
        assert success in operation["responses"]
        assert operation["security"] == [{"ServiceBearer": []}]
        for status in ("401", "403", "405", "409", "422", "500", "501", "503"):
            assert operation["responses"][status]["content"]["application/json"]["schema"] == {
                "$ref": "#/components/schemas/ErrorResponse"
            }
    put = spec["paths"][DOCUMENT_PATH]["put"]
    document_id = put["parameters"][0]
    assert document_id["name"] == "document_id"
    assert document_id["in"] == "path"
    assert document_id["required"] is True
    assert document_id["schema"]["type"] == "integer"
    assert document_id["schema"]["exclusiveMinimum"] == 0
    delete = spec["paths"][DOCUMENT_PATH]["delete"]
    version = next(item for item in delete["parameters"] if item["name"] == "source_version")
    assert version["in"] == "query"
    assert version["required"] is True
    assert version["schema"]["type"] == "integer"
    assert version["schema"]["exclusiveMinimum"] == 0
    assert "requestBody" not in delete
    assert "content" not in delete["responses"]["204"]
    assert "HTTPValidationError" not in spec["components"]["schemas"]
    assert "202" not in put["responses"]


def test_security_scheme_matches_runtime_and_health_is_public(app: FastAPI) -> None:
    spec = app.openapi()
    scheme = spec["components"]["securitySchemes"]["ServiceBearer"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    assert "SEARCH_SERVICE_CREDENTIALS" in scheme["description"]
    for path in ("/health/live", "/health/ready"):
        assert not spec["paths"][path]["get"].get("security")
    for path, method, permission in [
        (DOCUMENT_PATH, "put", "search:index"),
        (DOCUMENT_PATH, "delete", "search:delete"),
        (SEARCH_PATH, "post", "search:read"),
    ]:
        assert permission in spec["paths"][path][method]["description"]


def test_security_errors_match_the_openapi_contract(app: FastAPI) -> None:
    with TestClient(app) as anonymous:
        response = anonymous.post(SEARCH_PATH, json={})
    assert response.status_code == 401
    assert_documented_response(app.openapi(), SEARCH_PATH, "post", response)
    credential = app.state.settings.service_credentials["disabled"]
    with TestClient(app) as authenticated:
        response = authenticated.post(
            SEARCH_PATH,
            json={},
            headers={"Authorization": f"Bearer {credential.token.get_secret_value()}"},
        )
    assert response.status_code == 403
    assert_documented_response(app.openapi(), SEARCH_PATH, "post", response)


def test_schemas_expose_required_fields_defaults_and_constraints(app: FastAPI) -> None:
    schemas = app.openapi()["components"]["schemas"]
    document = schemas["IndexDocumentRequest"]
    assert set(document["required"]) == {
        "title",
        "content",
        "created_at",
        "modified_at",
        "source_version",
        "correspondent_id",
        "document_type_id",
        "tag_ids",
        "owner_id",
    }
    assert "document_id" not in document["properties"]
    assert document["properties"]["title"]["minLength"] == 1
    assert document["properties"]["title"]["pattern"] == r"\S"
    assert document["properties"]["created_at"]["format"] == "date-time"
    assert document["properties"]["created_at"]["pattern"]
    assert {"type": "null"} in document["properties"]["owner_id"]["anyOf"]
    assert document["properties"]["tag_ids"]["items"]["type"] == "integer"
    assert document["properties"]["source_version"]["exclusiveMinimum"] == 0
    receipt = schemas["IndexDocumentResponse"]
    assert set(receipt["required"]) == {
        "document_id",
        "source_version",
        "status",
        "payload_checksum",
        "index_generation",
    }
    assert receipt["properties"]["status"]["const"] == "completed"
    assert receipt["properties"]["payload_checksum"]["pattern"] == r"^[0-9a-f]{64}$"
    request = schemas["SearchRequest"]
    assert set(request["required"]) == {"query", "authorization_scope"}
    assert request["properties"]["query"]["maxLength"] == 4096
    pagination = schemas["Pagination"]["properties"]
    assert pagination["page"]["minimum"] == 1
    assert pagination["page"]["default"] == 1
    assert pagination["page_size"]["minimum"] == 1
    assert pagination["page_size"]["maximum"] == 100
    assert pagination["page_size"]["default"] == 20
    assert schemas["ResultPagination"]["properties"]["total"]["minimum"] == 0
    assert set(schemas["ResultPagination"]["required"]) == {"page", "page_size", "total"}
    assert schemas["SearchSort"]["properties"]["field"]["enum"] == [
        "relevance",
        "document_id",
        "title",
        "created_at",
        "modified_at",
    ]
    assert schemas["SearchSort"]["properties"]["direction"]["enum"] == ["asc", "desc"]
    assert schemas["AuthorizationScope"]["required"] == ["allowed_document_ids"]
    assert schemas["SearchResult"]["required"] == ["document_id"]
    assert set(schemas["Highlight"]["required"]) == {"field", "fragment", "spans"}
    assert set(schemas["HighlightSpan"]["required"]) == {"start", "end"}
    assert "code-point" in schemas["HighlightSpan"]["properties"]["start"]["description"]
    assert "UTF-16" in schemas["HighlightSpan"]["properties"]["end"]["description"]
    assert "Render as text" in schemas["SearchResult"]["properties"]["snippet"]["description"]
    assert set(schemas["SearchResponse"]["required"]) == {"results", "pagination"}
    for name, schema in schemas.items():
        if name != "HealthResponse":
            assert schema["additionalProperties"] is False


def test_example_requests_match_the_generated_schemas(
    app: FastAPI, document_payload: dict[str, Any], search_payload: dict[str, Any]
) -> None:
    spec = app.openapi()
    for path, method, payload in [
        (DOCUMENT_PATH, "put", document_payload),
        (SEARCH_PATH, "post", search_payload),
    ]:
        operation = spec["paths"][path][method]
        assert operation["requestBody"]["required"] is True
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        validate_schema_value(spec, schema, payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"page": 0},
        {"page": "1"},
        {"page": True},
        {"page_size": 101},
        {"page_size": 0},
        {"unknown": 1},
    ],
)
def test_openapi_pagination_rejects_invalid_values(app: FastAPI, payload: dict[str, Any]) -> None:
    schema = app.openapi()["components"]["schemas"]["Pagination"]
    assert list(OAS31Validator(schema).iter_errors(payload))


def test_successful_http_responses_match_openapi(
    app: FastAPI,
    contract_client: TestClient,
    application_ports: dict[str, AsyncMock],
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
) -> None:
    spec = app.openapi()
    assert_documented_response(
        spec,
        DOCUMENT_PATH,
        "put",
        contract_client.put("/internal/v1/index/documents/123", json=document_payload),
    )
    assert_documented_response(
        spec,
        DOCUMENT_PATH,
        "delete",
        contract_client.delete("/internal/v1/index/documents/123?source_version=16"),
    )
    application_ports["search"].return_value = {
        "results": [
            {
                "document_id": 123,
                "score": 2.45,
                "snippet": "Contrato...",
                "highlights": [
                    {
                        "field": "content",
                        "fragment": "Contrato encontrado",
                        "spans": [{"start": 0, "end": 8}],
                    }
                ],
            }
        ],
        "pagination": {"page": 1, "page_size": 20, "total": 1},
    }
    response = contract_client.post(SEARCH_PATH, json=search_payload)
    assert response.status_code == 200
    assert_documented_response(spec, SEARCH_PATH, "post", response)


def test_error_http_responses_match_openapi(
    app: FastAPI,
    client: TestClient,
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
) -> None:
    spec = app.openapi()
    for path, method, response in [
        (
            DOCUMENT_PATH,
            "put",
            client.put("/internal/v1/index/documents/123", json=document_payload),
        ),
        (
            DOCUMENT_PATH,
            "delete",
            client.delete("/internal/v1/index/documents/123?source_version=16"),
        ),
        (
            DOCUMENT_PATH,
            "put",
            client.put("/internal/v1/index/documents/invalid", json=document_payload),
        ),
        (DOCUMENT_PATH, "delete", client.delete("/internal/v1/index/documents/123")),
        (SEARCH_PATH, "post", client.post(SEARCH_PATH, json=search_payload)),
        (SEARCH_PATH, "post", client.post(SEARCH_PATH, json={"query": 123})),
    ]:
        assert response.status_code >= 400
        assert_documented_response(spec, path, method, response)


def test_health_responses_match_openapi(app: FastAPI, client: TestClient) -> None:
    spec = app.openapi()
    for path in ("/health/live", "/health/ready"):
        assert_documented_response(spec, path, "get", client.get(path))
    app.state.health.started = False
    assert_documented_response(spec, "/health/ready", "get", client.get("/health/ready"))
