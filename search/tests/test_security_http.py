import asyncio
import logging
import secrets
from collections.abc import Iterator
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from search_service.app import create_app
from search_service.config import Settings
from search_service.http.security import (
    AuthorizedServiceRoute,
    RequireServicePermission,
    get_authentication_context,
)
from search_service.security import ServiceCredential, ServicePermission

OPERATIONS = {
    "search": ("POST", "/internal/v1/search", ServicePermission.READ, 200),
    "index": ("PUT", "/internal/v1/index/documents/123", ServicePermission.INDEX, 200),
    "delete": (
        "DELETE",
        "/internal/v1/index/documents/123?source_version=16",
        ServicePermission.DELETE,
        204,
    ),
}


@pytest.fixture
def anonymous_client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as client:
        yield client


def invoke(
    client: TestClient,
    operation: str,
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
    headers: dict[str, str] | list[tuple[str, str]],
) -> httpx.Response:
    method, path, _, _ = OPERATIONS[operation]
    body = document_payload if operation == "index" else search_payload
    return cast(
        httpx.Response,
        client.request(method, path, json=body if operation != "delete" else None, headers=headers),
    )


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    "kind",
    [
        "absent",
        "empty",
        "empty_bearer",
        "scheme_only",
        "wrong_scheme",
        "invalid",
        "extra_word",
        "extra_space",
        "comma",
        "duplicate",
        "unicode",
        "oversized",
        "tab",
    ],
)
def test_authentication_rejects_before_use_cases_and_index_access(
    anonymous_client: TestClient,
    application_ports: dict[str, AsyncMock],
    opensearch_client: MagicMock,
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
    service_credentials: dict[str, ServiceCredential],
    operation: str,
    kind: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    token = service_credentials["paperless"].token.get_secret_value()
    invalid = secrets.token_urlsafe(32)
    headers: list[tuple[str, str]] = []
    values = {
        "empty": "",
        "empty_bearer": "Bearer ",
        "scheme_only": "Bearer",
        "wrong_scheme": f"Basic {token}",
        "invalid": f"Bearer {invalid}",
        "extra_word": f"Bearer {token} other",
        "extra_space": f"Bearer  {token}",
        "comma": f"Bearer {token}, Bearer {token}",
        "unicode": "Bearer " + "é" * 32,
        "oversized": "Bearer " + "x" * 513,
        "tab": f"Bearer\t{token}",
    }
    if kind == "duplicate":
        headers = [("Authorization", f"Bearer {token}")] * 2
    elif kind != "absent":
        headers = [("Authorization", values[kind])]
    # HTTPX encodes header strings as ASCII; bytes preserve malformed incoming octets.
    if kind == "unicode":
        response = anonymous_client.request(
            OPERATIONS[operation][0],
            OPERATIONS[operation][1],
            headers={b"Authorization": b"Bearer " + b"\xe9" * 32},
        )
    else:
        caplog.set_level(logging.INFO)
        response = invoke(
            anonymous_client,
            operation,
            document_payload,
            search_payload,
            [*headers, ("X-Request-ID", "security-test")],
        )
        assert response.headers["X-Request-ID"] == "security-test"
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["error"] == {
        "code": "UNAUTHORIZED",
        "message": "Service authentication is required.",
        "details": None,
        "request_id": response.headers["X-Request-ID"],
    }
    assert token not in response.text + caplog.text
    assert invalid not in response.text + caplog.text
    for port in application_ports.values():
        port.assert_not_called()
    opensearch_client.search.assert_not_awaited()
    opensearch_client.get.assert_not_awaited()
    opensearch_client.index.assert_not_awaited()


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("service_id", ["paperless", "reader", "indexer", "deleter", "disabled"])
def test_each_identity_can_only_perform_its_configured_operations(
    anonymous_client: TestClient,
    application_ports: dict[str, AsyncMock],
    opensearch_client: MagicMock,
    service_credentials: dict[str, ServiceCredential],
    document_payload: dict[str, Any],
    search_payload: dict[str, Any],
    service_id: str,
    operation: str,
) -> None:
    credential = service_credentials[service_id]
    response = invoke(
        anonymous_client,
        operation,
        document_payload,
        search_payload,
        {
            "Authorization": f"Bearer {credential.token.get_secret_value()}",
            "X-Service-Name": "paperless",
            "X-User-ID": "admin",
            "X-Permissions": "search:read search:index search:delete",
        },
    )
    _, _, permission, success = OPERATIONS[operation]
    if permission in credential.permissions:
        assert response.status_code == success
        application_ports[operation].assert_awaited_once()
    else:
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "FORBIDDEN"
        assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
        assert "WWW-Authenticate" not in response.headers
        for port in application_ports.values():
            port.assert_not_called()
    assert credential.token.get_secret_value() not in response.text
    opensearch_client.search.assert_not_awaited()
    opensearch_client.get.assert_not_awaited()
    opensearch_client.index.assert_not_awaited()


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/internal/v1/search"),
        ("PUT", "/internal/v1/index/documents/invalid"),
        ("DELETE", "/internal/v1/index/documents/invalid?source_version=invalid"),
    ],
)
@pytest.mark.parametrize("identity,status", [(None, 401), ("disabled", 403), ("paperless", 422)])
def test_security_precedes_json_path_and_query_validation(
    anonymous_client: TestClient,
    application_ports: dict[str, AsyncMock],
    service_credentials: dict[str, ServiceCredential],
    method: str,
    path: str,
    identity: str | None,
    status: int,
) -> None:
    headers = {"Content-Type": "application/json"}
    if identity is not None:
        headers["Authorization"] = (
            f"Bearer {service_credentials[identity].token.get_secret_value()}"
        )
    response = anonymous_client.request(
        method, path, content=b'{"content":"private-ocr",', headers=headers
    )
    assert response.status_code == status
    assert "private-ocr" not in response.text
    for port in application_ports.values():
        port.assert_not_called()


@pytest.mark.parametrize(
    "path",
    [
        "/internal",
        "/internal/v1/openapi.json",
        "/internal/v1/capabilities",
        "/internal/v1/search/",
        "/internal/v1/admin/reindex",
        "/internal/v2/index/documents/123",
    ],
)
def test_entire_internal_namespace_including_schema_requires_authentication(
    anonymous_client: TestClient,
    path: str,
) -> None:
    assert anonymous_client.get(path).status_code == 401


@pytest.mark.parametrize(
    "kind", ["query", "spoofed_identity", "forwarded_identity", "unknown_token"]
)
def test_untrusted_identity_and_credential_channels_are_rejected(
    anonymous_client: TestClient,
    auth_headers: dict[str, str],
    kind: str,
) -> None:
    headers = {"X-Service-Name": "paperless", "X-User-ID": "1", "X-Permissions": "search:read"}
    path = "/internal/v1/search"
    if kind == "query":
        path += f"?access_token={auth_headers['Authorization'].split(' ')[1]}"
    elif kind == "forwarded_identity":
        headers.update(
            {
                "X-Forwarded-Authorization": auth_headers["Authorization"],
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "127.0.0.1",
            }
        )
    elif kind == "unknown_token":
        headers["Authorization"] = f"Bearer {secrets.token_urlsafe(32)}"
    response = anonymous_client.post(path, json={"query": "contract"}, headers=headers)
    assert response.status_code == 401
    assert auth_headers["Authorization"].split(" ")[1] not in response.text


@pytest.mark.parametrize(
    "changes",
    [
        {"authorization_scope": None},
        {"authorization_scope": {}},
        {"authorization_scope": {"allowed_document_ids": "all"}},
        {"authorization_scope": {"allowed_document_ids": [True]}},
        {"authorization_scope": {"allowed_document_ids": [-1]}},
        {"authorization_scope": {"allowed_document_ids": ["123"]}},
        {"authorization_scope": {"allowed_document_ids": [], "all": True}},
        {"authorization_scope": {"allowed_document_ids": [], "admin": True}},
        {"all": True},
        {"admin": True},
        {"permissions": ["search:read"]},
    ],
)
def test_scope_bypasses_fail_validation_before_backend_access(
    client: TestClient,
    opensearch_client: MagicMock,
    search_payload: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    response = client.post("/internal/v1/search", json={**search_payload, **changes})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    opensearch_client.search.assert_not_awaited()


def test_missing_and_empty_scopes_never_become_unrestricted_searches(
    client: TestClient,
    opensearch_client: MagicMock,
) -> None:
    missing = client.post("/internal/v1/search?all=true&admin=true", json={"query": "contract"})
    assert missing.status_code == 422
    empty = client.post(
        "/internal/v1/search?all=true&admin=true",
        json={
            "query": "contract",
            "authorization_scope": {"allowed_document_ids": []},
        },
    )
    assert empty.status_code == 200
    assert empty.json() == {"results": [], "pagination": {"page": 1, "page_size": 20, "total": 0}}
    opensearch_client.search.assert_not_awaited()


def test_context_is_derived_from_validated_credentials_and_isolated_between_requests(
    app: FastAPI,
    service_credentials: dict[str, ServiceCredential],
) -> None:
    router = APIRouter(prefix="/internal/v1", route_class=AuthorizedServiceRoute)

    @router.get(
        "/context", dependencies=[Depends(RequireServicePermission(ServicePermission.READ))]
    )
    async def context_route(request: Request) -> dict[str, Any]:
        context = get_authentication_context(request)
        await asyncio.sleep(0)
        assert context is get_authentication_context(request)
        return {
            "service_id": context.service_id,
            "permissions": sorted(context.permissions),
            "request_id": context.request_id,
        }

    app.include_router(router)

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            responses = await asyncio.gather(
                *(
                    c.get(
                        "/internal/v1/context",
                        headers={
                            "Authorization": (
                                f"bEaReR {service_credentials[identity].token.get_secret_value()}"
                            ),
                            "X-Service-Name": "forged",
                            "X-Request-ID": f"request-{number}",
                        },
                    )
                    for number, identity in enumerate(["reader", "paperless"] * 4)
                )
            )
            for number, response in enumerate(responses):
                identity = "reader" if number % 2 == 0 else "paperless"
                assert response.status_code == 200
                assert response.json() == {
                    "service_id": identity,
                    "permissions": sorted(service_credentials[identity].permissions),
                    "request_id": f"request-{number}",
                }

    asyncio.run(exercise())


def test_new_internal_routes_require_an_explicit_permission() -> None:
    router = APIRouter(route_class=AuthorizedServiceRoute)
    with pytest.raises(ValueError, match="must declare a service permission"):
        router.add_api_route("/internal/v1/admin/reindex", lambda: None)


def test_health_checks_remain_public_and_only_expose_operational_status(
    anonymous_client: TestClient,
) -> None:
    for path, status in [("live", "UP"), ("ready", "READY")]:
        response = anonymous_client.get(f"/health/{path}", headers={"Authorization": "malformed"})
        assert response.status_code == 200
        assert response.json() == {"status": status, "service": "search-service"}


def test_development_without_credentials_cannot_access_internal_endpoints() -> None:
    with TestClient(create_app(Settings(service_credentials={}))) as client:
        assert client.post("/internal/v1/search").status_code == 401
        assert client.get("/health/live").status_code == 200


def test_credentials_are_isolated_per_application(auth_headers: dict[str, str]) -> None:
    other = Settings(
        service_credentials={"other": ServiceCredential(token=secrets.token_urlsafe(32))}
    )
    with TestClient(create_app(other)) as client:
        assert client.get("/internal/v1/openapi.json", headers=auth_headers).status_code == 401
