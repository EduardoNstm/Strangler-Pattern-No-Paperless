import logging

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from search_service.app import create_app
from search_service.config import Settings


def test_live(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "UP", "service": "search-service"}


def test_ready(client: TestClient) -> None:
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "READY", "service": "search-service"}


def test_lifecycle_controls_readiness(app: FastAPI, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    assert app.state.health.started is False
    with TestClient(app) as client:
        assert app.state.health.started is True
        assert client.get("/health/ready").status_code == 200
    assert app.state.health.started is False
    assert "Starting service=search-service" in caplog.text
    assert "Stopped service=search-service" in caplog.text


def test_live_and_not_ready_without_lifespan(app: FastAPI) -> None:
    with_client_without_startup = TestClient(app)
    response = with_client_without_startup.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "SERVICE_NOT_READY",
            "message": "The service is not ready.",
            "details": None,
            "request_id": response.headers["X-Request-ID"],
        }
    }
    assert with_client_without_startup.get("/health/live").status_code == 200
    with_client_without_startup.close()


def test_settings_are_injected_per_application() -> None:
    first = create_app(Settings(service_name="search-one"))
    second = create_app(Settings(service_name="search-two"))
    with TestClient(first) as first_client, TestClient(second) as second_client:
        assert first_client.get("/health/live").json()["service"] == "search-one"
        assert second_client.get("/health/ready").json()["service"] == "search-two"


def test_health_and_internal_contract_routes_are_registered(app: FastAPI) -> None:
    assert {route.path for route in app.routes if isinstance(route, APIRoute)} == {
        "/internal/v1/capabilities",
        "/health/live",
        "/health/ready",
        "/internal/v1/index/documents/{document_id}",
        "/internal/v1/search",
        "/internal/v1/suggest",
        "/internal/v1/similar",
        "/internal/v1/index/inventory",
        "/internal/v1/index/rebuilds/status",
        "/internal/v1/index/rebuilds/recover",
        "/internal/v1/index/rebuilds",
        "/internal/v1/index/rebuilds/{generation}/documents",
        "/internal/v1/index/rebuilds/{generation}/verify",
        "/internal/v1/index/rebuilds/{generation}/activate",
    }
