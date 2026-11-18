"""SEARCH-05 end-to-end checks against an explicitly configured disposable OpenSearch."""

import asyncio
import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl

from search_service.app import create_app
from search_service.config import Settings
from search_service.infrastructure.opensearch.client import create_client

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("OPENSEARCH_TEST_URL"), reason="OPENSEARCH_TEST_URL is not configured"
    ),
]

ALL_IDS = [2, 10, 20, 30, 40, 50, 60, 70, 80]
ACTIVE_IDS = [2, 10, 20, 40, 50, 60, 70, 80]


@pytest.fixture
def advanced_client(
    monkeypatch: pytest.MonkeyPatch,
    document_payload: dict[str, Any],
    auth_headers: dict[str, str],
    opensearch_test_connection: dict[str, Any],
) -> Iterator[TestClient]:
    monkeypatch.setattr("search_service.app.create_client", create_client)
    settings = Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index=f"test-search05-{uuid4().hex}",
        opensearch_timeout_seconds=5,
        opensearch_max_retries=0,
        **opensearch_test_connection,
    )
    # IDs deliberately distinguish numeric equality from partial text matches.
    documents = [
        (2, "Álfa contrato", "arquivo", 12, 3, [1, 4], 1, 5),
        (10, "Alfa contrato", "arquivo", 15, 3, [1, 4, 7], 2, 6),
        (20, "Beta", "contrato", 12, 4, [1], 3, 7),
        (30, "Removido contrato", "contrato", 12, 3, [1, 4], 2, 5),
        (40, "Gamma contrato", "arquivo", 120, 30, [10, 40], 4, 6),
        (50, "Delta", "fatura", 12, 3, [1, 4], 5, None),
        (60, "Outro", "contrato", None, None, [], 6, 7),
        (70, "Sem busca", "fatura", 15, 4, [4], 7, 5),
        (80, "Z" * 1025, "contrato", 12, 3, [1, 4], 8, 6),
    ]
    try:
        with TestClient(create_app(settings), headers=auth_headers) as client:
            for document_id, title, content, correspondent, kind, tags, day, owner in documents:
                payload = {
                    **document_payload,
                    "title": title,
                    "content": content,
                    "correspondent_id": correspondent,
                    "document_type_id": kind,
                    "tag_ids": tags,
                    "created_at": f"2026-01-{day:02d}T00:00:00Z",
                    "modified_at": f"2026-02-{day:02d}T00:00:00Z",
                    "owner_id": owner,
                }
                assert (
                    client.put(
                        f"/internal/v1/index/documents/{document_id}", json=payload
                    ).status_code
                    == 200
                )
            assert (
                client.delete("/internal/v1/index/documents/30?source_version=16").status_code
                == 204
            )
            yield client
    finally:

        async def cleanup() -> None:
            assert settings.opensearch_index.startswith("test-search05-")
            client = create_client(settings)
            try:
                await client.indices.delete(index=settings.opensearch_index, params={"ignore": 404})
            finally:
                await client.close()

        asyncio.run(cleanup())


def search(client: TestClient, **changes: Any) -> dict[str, Any]:
    response = client.post(
        "/internal/v1/search",
        json={
            "query": "",
            "filters": {"created_at_from": "2026-01-01T00:00:00Z"},
            "sort": {"field": "document_id", "direction": "asc"},
            "authorization_scope": {"allowed_document_ids": ALL_IDS},
            **changes,
        },
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_real_filter_combinations_text_dates_and_exact_ids(advanced_client: TestClient) -> None:
    cases: list[tuple[str, dict[str, Any], list[int]]] = [
        ("", {"correspondent_ids": [12]}, [2, 20, 50, 80]),
        ("", {"correspondent_ids": [12, 15]}, [2, 10, 20, 50, 70, 80]),
        ("", {"document_type_ids": [3]}, [2, 10, 50, 80]),
        ("", {"document_type_ids": [3, 4]}, [2, 10, 20, 50, 70, 80]),
        ("", {"tag_ids": [1, 4]}, [2, 10, 50, 80]),
        ("", {"tag_ids": [1, 4, 1]}, [2, 10, 50, 80]),
        ("contrato", {"tag_ids": [1, 4]}, [2, 10, 80]),
        ("contrato", {}, [2, 10, 20, 40, 60, 80]),
        (
            "contrato",
            {"correspondent_ids": [12, 15], "document_type_ids": [3], "tag_ids": [1, 4]},
            [2, 10, 80],
        ),
        (
            "contrato",
            {
                "correspondent_ids": [12, 15],
                "document_type_ids": [3],
                "tag_ids": [1, 4],
                "created_at_from": "2025-12-31T21:00:00-03:00",
                "created_at_to": "2026-01-03T00:00:00Z",
            },
            [2, 10],
        ),
        ("", {"created_at_from": "2026-01-05T00:00:00Z"}, [50, 60, 70, 80]),
        ("", {"created_at_to": "2026-01-02T00:00:00Z"}, [2, 10]),
        (
            "",
            {
                "created_at_from": "2026-01-02T03:00:00+03:00",
                "created_at_to": "2026-01-04T00:00:00Z",
            },
            [10, 20, 40],
        ),
        (
            "",
            {
                "created_at_from": "2026-01-01T21:00:00-03:00",
                "created_at_to": "2026-01-02T03:00:00+03:00",
            },
            [10],
        ),
        ("", {"correspondent_ids": [999]}, []),
        ("*:*", {"tag_ids": [1, 4]}, []),
    ]
    for text, filters, expected in cases:
        result = search(advanced_client, query=text, filters=filters)
        assert [hit["document_id"] for hit in result["results"]] == expected, (text, filters)
        assert result["pagination"]["total"] == len(expected)
        assert all(hit["score"] is not None for hit in result["results"])
        if not text:
            assert all(
                hit["snippet"] is None and hit["highlights"] == [] for hit in result["results"]
            )
            assert all(hit["score"] == 0 for hit in result["results"])
        else:
            assert all(hit["highlights"] and hit["snippet"] for hit in result["results"])


def test_real_sorting_normalized_titles_missing_values_and_relevance(
    advanced_client: TestClient,
) -> None:
    cases = [
        ("document_id", "asc", ACTIVE_IDS),
        ("document_id", "desc", list(reversed(ACTIVE_IDS))),
        ("created_at", "asc", ACTIVE_IDS),
        ("created_at", "desc", list(reversed(ACTIVE_IDS))),
        ("modified_at", "asc", ACTIVE_IDS),
        ("modified_at", "desc", list(reversed(ACTIVE_IDS))),
        ("title", "asc", [2, 10, 20, 50, 40, 60, 70, 80]),
        ("title", "desc", [70, 60, 40, 50, 20, 2, 10, 80]),
        ("relevance", "asc", ACTIVE_IDS),
        ("relevance", "desc", ACTIVE_IDS),
    ]
    for field, direction, expected in cases:
        changes = {"sort": {"field": field, "direction": direction}}
        result = search(advanced_client, **changes)
        assert [hit["document_id"] for hit in result["results"]] == expected, changes
        assert result["pagination"]["total"] == len(expected)
        assert result == search(advanced_client, **changes)

    for direction in ["asc", "desc"]:
        result = search(
            advanced_client, query="contrato", sort={"field": "relevance", "direction": direction}
        )
        scores = [hit["score"] for hit in result["results"]]
        assert scores == sorted(scores, reverse=direction == "desc")


def test_real_scopes_totals_tombstones_and_pagination_never_leak_documents(
    advanced_client: TestClient,
) -> None:
    for scope, expected in [
        ([2, 10, 20, 30, 40, 80], [2, 10, 80]),
        ([2, 30, 80], [2, 80]),
        ([10, 20], [10]),
        ([2, 2, 10], [2, 10]),
        ([30], []),
        ([999], []),
        ([], []),
    ]:
        ids = []
        for page in range(1, len(expected) + 2):
            result = search(
                advanced_client,
                query="contrato",
                filters={"tag_ids": [1, 4]},
                authorization_scope={"allowed_document_ids": scope},
                pagination={"page": page, "page_size": 1},
                sort={"field": "title", "direction": "asc"},
            )
            page_ids = [hit["document_id"] for hit in result["results"]]
            assert page_ids == expected[page - 1 : page]
            assert result["pagination"] == {"page": page, "page_size": 1, "total": len(expected)}
            assert set(page_ids).issubset(scope)
            ids.extend(page_ids)
        assert ids == expected
        assert len(ids) == len(set(ids))

    for payload in [
        {"query": "contrato"},
        {"query": "contrato", "authorization_scope": {}},
        {"query": "contrato", "authorization_scope": {"allowed_document_ids": "all"}},
        {"query": "", "authorization_scope": {"allowed_document_ids": ALL_IDS}},
    ]:
        response = advanced_client.post("/internal/v1/search", json=payload)
        assert response.status_code == 422
        assert "results" not in response.json()
        assert "total" not in response.json()["error"]


def test_real_date_bounds_use_existing_index_precision(
    advanced_client: TestClient, document_payload: dict[str, Any]
) -> None:
    for document_id, created in [
        (90, "2026-01-01T00:00:00.123456Z"),
        (91, "2026-01-01T00:00:00.124000Z"),
        (92, "1969-12-31T23:59:59.123456Z"),
    ]:
        response = advanced_client.put(
            f"/internal/v1/index/documents/{document_id}",
            json={**document_payload, "created_at": created},
        )
        assert response.status_code == 200
    for lower, upper, expected in [
        ("2026-01-01T00:00:00.123456Z", "2026-01-01T00:00:00.123456Z", [90]),
        ("2026-01-01T00:00:00.123999Z", "2026-01-01T00:00:00.123999Z", [90]),
        ("2026-01-01T00:00:00.124000Z", "2026-01-01T00:00:00.124000Z", [91]),
        ("1969-12-31T23:59:59.123456Z", "1969-12-31T23:59:59.123456Z", [92]),
    ]:
        result = search(
            advanced_client,
            filters={"created_at_from": lower, "created_at_to": upper},
            authorization_scope={"allowed_document_ids": [90, 91, 92]},
        )
        assert [hit["document_id"] for hit in result["results"]] == expected
        assert result["pagination"]["total"] == len(expected)
