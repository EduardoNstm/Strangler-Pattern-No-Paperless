"""SEARCH-05 query composition, validation, sorting and scoped HTTP tests."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from search_service.app import create_app
from search_service.application.search import DocumentSearcher, TextSearch
from search_service.config import Settings
from search_service.contracts import SearchRequest
from search_service.errors import InvalidSearchQuery
from search_service.infrastructure.opensearch.query import build_text_query


def advanced_request(**changes: Any) -> SearchRequest:
    return SearchRequest.model_validate(
        {
            "query": "contrato",
            "authorization_scope": {"allowed_document_ids": [2, 10, 123]},
            **changes,
        }
    )


@pytest.mark.parametrize(
    "filters,expected",
    [
        ({"correspondent_ids": [12, 15, 12]}, [{"terms": {"correspondent_id": [12, 15]}}]),
        ({"document_type_ids": [3, 7]}, [{"terms": {"document_type_id": [3, 7]}}]),
        ({"tag_ids": [1, 4, 1]}, [{"term": {"tag_ids": 1}}, {"term": {"tag_ids": 4}}]),
        (
            {"created_at_from": "2026-01-01T03:00:00.123456+03:00"},
            [{"range": {"created_at": {"gte": "2026-01-01T00:00:00.123456+00:00"}}}],
        ),
        (
            {"created_at_to": "2025-12-31T21:00:00-03:00"},
            [{"range": {"created_at": {"lte": "2026-01-01T00:00:00.000000+00:00"}}}],
        ),
        (
            {
                "created_at_from": "2026-01-01T00:00:00Z",
                "created_at_to": "2026-01-01T03:00:00+03:00",
            },
            [
                {
                    "range": {
                        "created_at": {
                            "gte": "2026-01-01T00:00:00.000000+00:00",
                            "lte": "2026-01-01T00:00:00.000000+00:00",
                        }
                    }
                }
            ],
        ),
        ({"correspondent_ids": [], "document_type_ids": [], "tag_ids": []}, []),
        ({"created_at_from": None, "created_at_to": None}, []),
    ],
)
def test_filters_translate_to_exact_engine_conditions(
    filters: dict[str, Any], expected: list[dict[str, Any]]
) -> None:
    body = build_text_query(advanced_request(filters=filters), timeout_seconds=10)
    assert body["query"]["bool"]["filter"] == [
        *expected,
        {"term": {"deleted": False}},
        {"terms": {"document_id": [2, 10, 123]}},
    ]


@pytest.mark.parametrize("text", ["contrato", "", " \n\t"])
def test_all_filter_groups_and_scope_are_combined_before_pagination(text: str) -> None:
    request = advanced_request(
        query=text,
        filters={
            "correspondent_ids": [12, 15],
            "document_type_ids": [3, 4],
            "tag_ids": [1, 7],
            "created_at_from": "2026-01-01T00:00:00Z",
            "created_at_to": "2026-12-31T23:59:59Z",
        },
        pagination={"page": 2, "page_size": 1},
    )
    body = build_text_query(request, timeout_seconds=10)
    conditions = body["query"]["bool"]["filter"]
    assert conditions == [
        {"terms": {"correspondent_id": [12, 15]}},
        {"terms": {"document_type_id": [3, 4]}},
        {"term": {"tag_ids": 1}},
        {"term": {"tag_ids": 7}},
        {
            "range": {
                "created_at": {
                    "gte": "2026-01-01T00:00:00.000000+00:00",
                    "lte": "2026-12-31T23:59:59.000000+00:00",
                }
            }
        },
        {"term": {"deleted": False}},
        {"terms": {"document_id": [2, 10, 123]}},
    ]
    assert ("must" in body["query"]["bool"]) == bool(text.strip())
    assert body["sort"] == [{"_score": "desc"}, {"document_id": "asc"}]
    assert body["from"] == body["size"] == 1
    assert body["track_total_hits"] is True
    assert "post_filter" not in body


@pytest.mark.parametrize(
    "field,indexed_field",
    [
        ("relevance", "_score"),
        ("document_id", "document_id"),
        ("title", "title.sort"),
        ("created_at", "created_at"),
        ("modified_at", "modified_at"),
    ],
)
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_sort_whitelist_direction_missing_values_and_stable_ties(
    field: str, indexed_field: str, direction: str
) -> None:
    body = build_text_query(
        advanced_request(sort={"field": field, "direction": direction}), timeout_seconds=10
    )
    expected: list[dict[str, Any]] = [{indexed_field: {"order": direction, "missing": "_last"}}]
    if field == "relevance":
        expected = [{"_score": direction}]
    if field != "document_id":
        expected.append({"document_id": "asc"})
    assert body["sort"] == expected
    # Metadata sorting must still return finite native scores in the SEARCH-04 converter.
    assert body["track_scores"] is True


def test_empty_scope_is_match_none_even_when_the_adapter_is_called_directly() -> None:
    request = advanced_request(authorization_scope={"allowed_document_ids": []})
    body = build_text_query(request, timeout_seconds=10)
    assert {"match_none": {}} in body["query"]["bool"]["filter"]


def test_repeated_scope_ids_are_deduplicated_without_mutating_the_request() -> None:
    request = advanced_request(authorization_scope={"allowed_document_ids": [123, 123, 2]})
    body = build_text_query(request, timeout_seconds=10)
    assert body["query"]["bool"]["filter"][-1] == {"terms": {"document_id": [123, 2]}}
    assert request.authorization_scope.allowed_document_ids == [123, 123, 2]


@pytest.mark.parametrize(
    "changes",
    [
        {"query": "", "filters": {"tag_ids": [1]}},
        {"filters": {"correspondent_ids": [12]}},
        {"sort": {"field": "modified_at", "direction": "asc"}},
    ],
)
def test_empty_scope_short_circuits_all_supported_searches(changes: dict[str, Any]) -> None:
    backend = AsyncMock(spec=TextSearch)
    request = advanced_request(authorization_scope={"allowed_document_ids": []}, **changes)
    result = asyncio.run(DocumentSearcher(backend)(request))
    assert result.results == [] and result.pagination.total == 0
    backend.search.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"authorization_scope": None},
        {"authorization_scope": {}},
        {"authorization_scope": {"allowed_document_ids": None}},
        {"authorization_scope": {"allowed_document_ids": [False]}},
        {"authorization_scope": {"allowed_document_ids": [-1]}},
        {"authorization_scope": {"allowed_document_ids": [2**63]}},
        {"authorization_scope": {"allowed_document_ids": [123], "unrestricted": True}},
        {"filters": {"tag_ids": [1, "4"]}},
        {"filters": {"correspondent_ids": [1.0]}},
        {"filters": {"document_type_ids": [2**63]}},
        {"filters": {"modified_at_from": "2026-01-01T00:00:00Z"}},
        {"filters": {"tag_ids": [1], "tag_mode": "ANY"}},
        {"filters": {"created_at_from": "now-1d"}},
        {"filters": {"created_at_to": "2026-02-30T00:00:00Z"}},
        {"filters": {"created_at_from": "2026-01-01T00:00:00"}},
        {
            "filters": {
                "created_at_from": "2026-01-01T00:00:00-03:00",
                "created_at_to": "2026-01-01T00:00:00Z",
            }
        },
        {"query": "", "filters": {"tag_ids": [], "created_at_from": None}},
        {"sort": {"field": "title.sort"}},
        {"sort": {"direction": "DESC"}},
        {"unrestricted": True},
    ],
)
def test_invalid_advanced_requests_fail_closed_with_the_global_error_envelope(
    opensearch_client: MagicMock, changes: dict[str, Any], auth_headers: dict[str, str]
) -> None:
    payload = advanced_request().model_dump(mode="json")
    payload.update(changes)
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.post("/internal/v1/search", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.json()["error"]["details"] is None
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
    opensearch_client.search.assert_not_awaited()


def test_missing_scope_never_queries_the_engine(
    opensearch_client: MagicMock, auth_headers: dict[str, str]
) -> None:
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.post("/internal/v1/search", json={"query": "contrato"})
    assert response.status_code == 422
    opensearch_client.search.assert_not_awaited()


def test_query_construction_failure_uses_existing_error_handling(
    opensearch_client: MagicMock, monkeypatch: pytest.MonkeyPatch, auth_headers: dict[str, str]
) -> None:
    builder = MagicMock(side_effect=InvalidSearchQuery("The search criteria could not be built."))
    monkeypatch.setattr("search_service.infrastructure.opensearch.search.build_text_query", builder)
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.post(
            "/internal/v1/search", json=advanced_request().model_dump(mode="json")
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_SEARCH_QUERY"
    opensearch_client.search.assert_not_awaited()
