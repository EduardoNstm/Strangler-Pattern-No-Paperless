from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from opensearchpy import ConnectionTimeout, NotFoundError

from search_service.app import create_app
from search_service.config import Settings
from search_service.security import ServiceCredential

pytestmark = pytest.mark.contract
PATH = "/internal/v1/capabilities"
INDEX = "search-documents-v1"


def test_authenticated_capabilities_match_completed_receipt(
    client: TestClient, opensearch_client: MagicMock, document_payload: dict[str, Any]
) -> None:
    response = client.get(PATH)
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "contract_version": "1.0",
        "schema_version": 3,
        "index_generation": "test-generation-0001",
        "checksum_algorithm": "sha256-canonical-json-v1",
        "capabilities": {
            "synchronous_indexing": True,
            "persistent_tombstones": True,
            "monotonic_source_versions": True,
            "idempotent_replay": True,
            "payload_checksum": True,
            "authorization_before_pagination": True,
        },
    }
    opensearch_client.indices.create.assert_not_awaited()
    opensearch_client.index.assert_not_awaited()
    opensearch_client.get.side_effect = NotFoundError(404, "Not Found", {"found": False})
    receipt = client.put("/internal/v1/index/documents/123", json=document_payload)
    assert receipt.status_code == 200
    assert receipt.json()["index_generation"] == body["index_generation"]
    assert receipt.json()["status"] == "completed"


def test_capabilities_requires_authentication_but_grants_no_operation_permissions(
    app: Any, service_credentials: dict[str, ServiceCredential]
) -> None:
    with TestClient(app) as client:
        assert client.get(PATH).status_code == 401
        headers = {
            "Authorization": f"Bearer {service_credentials['disabled'].token.get_secret_value()}"
        }
        assert client.get(PATH, headers=headers).status_code == 200
        assert client.post("/internal/v1/search", json={}, headers=headers).status_code == 403


@pytest.mark.parametrize("failure", ["missing", "unavailable", "incompatible", "no_uuid"])
def test_capabilities_never_invents_a_generation(
    client: TestClient, opensearch_client: MagicMock, failure: str
) -> None:
    if failure == "missing":
        opensearch_client.indices.get.side_effect = NotFoundError(404, "index_not_found_exception")
    elif failure == "unavailable":
        opensearch_client.indices.get.side_effect = ConnectionTimeout("TIMEOUT", "private-value")
    elif failure == "incompatible":
        opensearch_client.indices.get.return_value[INDEX]["mappings"]["dynamic"] = "true"
    else:
        opensearch_client.indices.get.return_value[INDEX]["settings"]["index"].pop("uuid")
    response = client.get(PATH)
    assert response.status_code == 503
    assert "index_generation" not in response.json()
    assert "private-value" not in response.text
    opensearch_client.indices.create.assert_not_awaited()


def test_custom_use_cases_do_not_advertise_unverified_capabilities(
    auth_headers: dict[str, str],
) -> None:
    app = create_app(Settings(environment="test"), index_document=AsyncMock())
    with TestClient(app, headers=auth_headers) as client:
        body = client.get(PATH).json()
    assert body["capabilities"]["synchronous_indexing"] is False
    assert body["capabilities"]["payload_checksum"] is False
    assert body["capabilities"]["monotonic_source_versions"] is False


def test_capabilities_without_a_generation_provider_is_not_available(
    auth_headers: dict[str, str],
) -> None:
    app = create_app(
        Settings(environment="test"),
        index_document=AsyncMock(),
        delete_document=AsyncMock(),
        search_documents=AsyncMock(),
    )
    with TestClient(app, headers=auth_headers) as client:
        assert client.get(PATH).status_code == 501
