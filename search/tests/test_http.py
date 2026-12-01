import asyncio
import logging
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from search_service.errors import ApplicationError
from search_service.logging import request_id_context

pytestmark = pytest.mark.contract


def test_generated_request_ids_are_unique(client: TestClient) -> None:
    ids = [client.get("/health/live").headers["X-Request-ID"] for _ in range(2)]
    assert ids[0] != ids[1]
    assert all(UUID(value).version == 4 for value in ids)
    assert request_id_context.get() == "-"


@pytest.mark.parametrize("request_id", ["a", "client-123_ABC.test", "x" * 128])
def test_valid_request_id_is_preserved(client: TestClient, request_id: str) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": request_id})
    assert response.headers["X-Request-ID"] == request_id


@pytest.mark.parametrize("request_id", ["", "x" * 129, "bad id", ".bad", "bad/id", "bad\r\nid"])
def test_invalid_request_id_is_replaced(client: TestClient, request_id: str) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": request_id})
    assert response.headers["X-Request-ID"] != request_id
    assert UUID(response.headers["X-Request-ID"]).version == 4


def test_duplicate_request_id_is_replaced(client: TestClient) -> None:
    response = client.get(
        "/health/live", headers=[("X-Request-ID", "first"), ("X-Request-ID", "second")]
    )
    assert UUID(response.headers["X-Request-ID"]).version == 4


@pytest.mark.parametrize(
    ("method", "path", "status", "code", "message"),
    [
        ("GET", "/missing", 404, "NOT_FOUND", "Not Found."),
        ("POST", "/health/live", 405, "METHOD_NOT_ALLOWED", "Method Not Allowed."),
    ],
)
def test_http_errors_are_standardized(
    client: TestClient, method: str, path: str, status: int, code: str, message: str
) -> None:
    response = client.request(method, path, headers={"X-Request-ID": "error-test"})
    assert response.status_code == status
    assert response.json() == {
        "error": {
            "code": code,
            "message": message,
            "details": None,
            "request_id": "error-test",
        }
    }
    assert response.headers["X-Request-ID"] == "error-test"
    if status == 405:
        assert "GET" in response.headers["Allow"]


def test_known_application_error(app: FastAPI) -> None:
    @app.get("/test-error")
    async def expected_failure() -> None:
        raise ApplicationError("CONFLICT", "The operation conflicts with the current state.", 409)

    with TestClient(app) as client:
        response = client.get("/test-error", headers={"X-Request-ID": "known-error"})
    assert response.status_code == 409
    assert response.json()["error"] == {
        "code": "CONFLICT",
        "message": "The operation conflicts with the current state.",
        "details": None,
        "request_id": "known-error",
    }


def test_unexpected_exception_is_safe_and_correlated(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/test-error")
    async def unexpected_failure() -> None:
        raise RuntimeError("password=private-value; /private/internal/path")

    caplog.set_level(logging.INFO)
    with TestClient(app) as client:
        response = client.get("/test-error", headers={"X-Request-ID": "unexpected-error"})
    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "An internal error occurred.",
            "details": None,
            "request_id": "unexpected-error",
        }
    }
    assert response.headers["X-Request-ID"] == "unexpected-error"
    assert "private-value" not in response.text + caplog.text
    assert "/private/internal/path" not in response.text + caplog.text
    errors = [record for record in caplog.records if "Unhandled exception" in record.message]
    assert len(errors) == 1
    assert errors[0].__dict__["request_id"] == "unexpected-error"
    assert "RuntimeError" in errors[0].message


def test_http_exception_details_are_not_exposed(app: FastAPI) -> None:
    @app.get("/test-error")
    async def http_failure() -> None:
        raise HTTPException(400, detail="token=private-value")

    with TestClient(app) as client:
        response = client.get("/test-error")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "BAD_REQUEST"
    assert "private-value" not in response.text


def test_request_validation_is_standardized(app: FastAPI) -> None:
    @app.get("/test-validation")
    async def validated_route(value: int) -> dict[str, int]:
        return {"value": value}

    with TestClient(app) as client:
        response = client.get("/test-validation?value=private-value")
    assert response.status_code == 422
    assert response.json()["error"] == {
        "code": "INVALID_PARAMETER",
        "message": "Request parameter validation failed.",
        "details": None,
        "request_id": response.headers["X-Request-ID"],
    }
    assert "private-value" not in response.text


def test_concurrent_requests_have_isolated_context(app: FastAPI) -> None:
    @app.get("/test-context")
    async def context_route() -> dict[str, str]:
        before = request_id_context.get()
        await asyncio.sleep(0)
        return {"before": before, "after": request_id_context.get()}

    async def exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            responses = await asyncio.gather(
                *(
                    client.get("/test-context", headers={"X-Request-ID": f"req-{i}"})
                    for i in range(8)
                )
            )
        for i, response in enumerate(responses):
            assert response.json() == {"before": f"req-{i}", "after": f"req-{i}"}
            assert response.headers["X-Request-ID"] == f"req-{i}"
        assert request_id_context.get() == "-"

    asyncio.run(exercise())
