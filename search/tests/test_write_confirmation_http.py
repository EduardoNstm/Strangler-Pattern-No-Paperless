from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from opensearchpy import ConnectionTimeout, NotFoundError

from search_service.app import create_app
from search_service.config import Settings

pytestmark = pytest.mark.contract
PATH = "/internal/v1/index/documents/123"


def test_persisted_writes_with_lost_ack_are_replayed_before_confirming_success(
    opensearch_client: MagicMock,
    document_payload: dict[str, Any],
    auth_headers: dict[str, str],
) -> None:
    state: dict[str, Any] | None = None
    sequence = -1
    lose_ack = False

    async def get(**kwargs: Any) -> dict[str, Any]:
        if state is None:
            raise NotFoundError(404, "Not Found", {"found": False})
        return {"_source": deepcopy(state), "_seq_no": sequence, "_primary_term": 1}

    async def persist(**kwargs: Any) -> dict[str, Any]:
        nonlocal state, sequence
        params = kwargs["params"]
        assert params["refresh"] == "wait_for"
        if state is None:
            assert params["op_type"] == "create"
        else:
            assert (params["if_seq_no"], params["if_primary_term"]) == (sequence, 1)
        state = deepcopy(kwargs["body"])
        sequence += 1
        if lose_ack:
            raise ConnectionTimeout("TIMEOUT", "private-value")
        return dict(opensearch_client.index.return_value)

    opensearch_client.get.side_effect = get
    opensearch_client.index.side_effect = persist
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        lose_ack = True
        response = client.put(PATH, json=document_payload)
        assert response.status_code == 503
        assert state is not None
        assert "status" not in response.json()
        assert "private-value" not in response.text
        count = opensearch_client.index.await_count

        lose_ack = False
        response = client.put(PATH, json=document_payload)
        assert response.status_code == 200
        receipt = response.json()
        assert receipt["status"] == "completed"
        assert receipt["source_version"] == 15
        # A realtime GET alone cannot confirm visibility: replay must CAS-write and refresh.
        assert opensearch_client.index.await_count == count + 1
        assert client.put(PATH, json=document_payload).json() == receipt
        assert (
            client.put(PATH, json={**document_payload, "content": "divergent"}).status_code == 409
        )
        assert client.put(PATH, json={**document_payload, "source_version": 14}).status_code == 409
        assert client.delete(PATH, params={"source_version": 15}).status_code == 409

        newer = client.put(PATH, json={**document_payload, "source_version": 16})
        assert newer.status_code == 200
        assert newer.json()["payload_checksum"] == receipt["payload_checksum"]
        assert newer.json()["source_version"] == 16

        lose_ack = True
        response = client.delete(PATH, params={"source_version": 17})
        assert response.status_code == 503
        assert state is not None and state["indexed_at"]
        assert {k: v for k, v in state.items() if k != "indexed_at"} == {
            "document_id": 123,
            "source_version": 17,
            "deleted": True,
        }
        count = opensearch_client.index.await_count
        lose_ack = False
        for _ in range(2):
            response = client.delete(PATH, params={"source_version": 17})
            assert response.status_code == 204
            assert response.content == b""
        assert opensearch_client.index.await_count == count + 2
        assert client.delete(PATH, params={"source_version": 16}).status_code == 409
        assert client.put(PATH, json={**document_payload, "source_version": 17}).status_code == 409
        assert client.put(PATH, json={**document_payload, "source_version": 18}).status_code == 200
