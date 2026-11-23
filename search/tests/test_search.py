import asyncio
from inspect import unwrap
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from opensearchpy import (
    ConnectionError,
    ConnectionTimeout,
    NotFoundError,
    RequestError,
    TransportError,
)

from search_service.app import create_app
from search_service.application.search import DocumentSearcher, TextSearch
from search_service.config import Settings
from search_service.contracts import Pagination, SearchRequest
from search_service.errors import (
    IndexMissing,
    InvalidSearchQuery,
    SearchExecutionFailed,
    SearchUnavailable,
)
from search_service.infrastructure.opensearch.query import build_text_query
from search_service.infrastructure.opensearch.results import convert_search_response
from search_service.infrastructure.opensearch.search import OpenSearchTextSearch
from search_service.infrastructure.opensearch.store import OpenSearchStore


def engine_response(*documents: tuple[int, float], total: int | None = None) -> dict[str, Any]:
    return {
        "timed_out": False,
        "_shards": {"total": 1, "successful": 1, "failed": 0},
        "hits": {
            "total": {"value": len(documents) if total is None else total, "relation": "eq"},
            "hits": [
                {
                    "_source": {"document_id": document_id, "content": "private-value"},
                    "_score": score,
                    "highlight": {"content": ["private-value"]},
                }
                for document_id, score in documents
            ],
        },
    }


def request_payload(**changes: Any) -> dict[str, Any]:
    return {"query": "contrato", "authorization_scope": {"allowed_document_ids": []}, **changes}


def scoped_request(text: str = "contrato", pagination: Pagination | None = None) -> SearchRequest:
    return SearchRequest.model_validate(
        request_payload(
            query=text,
            pagination=(pagination or Pagination()).model_dump(),
            authorization_scope={"allowed_document_ids": list(range(1, 131))},
        )
    )


@pytest.mark.parametrize(
    "text",
    [
        "contrato",
        "contrato prestação serviços",
        'title:(*) OR *:* + - ! {} [] ^ ~ ? / \\ "',
        "  AÇÃO café 日本語 😀\n\t ",
        '{"script":{"source":"private-value"}}',
        "*",
        "a" * 4096,
    ],
)
def test_structured_query_preserves_text_and_only_searches_title_and_ocr(text: str) -> None:
    body = build_text_query(scoped_request(text), timeout_seconds=1.25)
    assert body["query"] == {
        "bool": {
            "filter": [
                {"term": {"deleted": False}},
                {"terms": {"document_id": list(range(1, 131))}},
            ],
            "must": [
                {
                    "multi_match": {
                        "query": text,
                        "fields": ["title^2", "content"],
                        "type": "most_fields",
                        "operator": "or",
                        "zero_terms_query": "none",
                    }
                }
            ],
        }
    }
    assert body["sort"] == [{"_score": "desc"}, {"document_id": "asc"}]
    assert body["track_total_hits"] is True
    assert body["track_scores"] is True
    assert body["_source"] == ["document_id"]
    assert body["timeout"] == "1250ms"
    assert body["highlight"]["highlight_query"] == body["query"]["bool"]["must"][0]
    assert "script" not in body


@pytest.mark.parametrize("page,size,offset", [(1, 20, 0), (3, 20, 40), (100, 100, 9900)])
def test_query_paginates_in_the_engine(page: int, size: int, offset: int) -> None:
    body = build_text_query(
        scoped_request(pagination=Pagination(page=page, page_size=size)), timeout_seconds=10
    )
    assert body["from"] == offset
    assert body["size"] == size


@pytest.mark.parametrize("page,size", [(101, 100), (501, 20), (10**30, 1)])
def test_deep_pagination_is_rejected_before_using_backend(
    opensearch_client: MagicMock, page: int, size: int
) -> None:
    backend = OpenSearchTextSearch(OpenSearchStore(opensearch_client, Settings()))
    with pytest.raises(InvalidSearchQuery):
        asyncio.run(
            backend.search(scoped_request(pagination=Pagination(page=page, page_size=size)))
        )
    opensearch_client.search.assert_not_awaited()
    opensearch_client.indices.get.assert_not_awaited()


@pytest.mark.parametrize(
    "page,size,documents,total",
    [
        (1, 20, [(10, 3.2), (2, 1.1)], 2),
        (1, 2, [(2, 1.1), (10, 1.1)], 5),
        (2, 2, [(11, 0.9), (12, 0.8)], 5),
        (3, 2, [(13, 0.1)], 5),
        (4, 2, [], 5),
        (1, 20, [], 0),
        (100, 100, [], 0),
    ],
)
def test_adapter_preserves_ranking_and_exact_totals_without_leaking_source(
    opensearch_client: MagicMock,
    page: int,
    size: int,
    documents: list[tuple[int, float]],
    total: int,
) -> None:
    opensearch_client.search.side_effect = None
    opensearch_client.search.return_value = engine_response(*documents, total=total)
    store = OpenSearchStore(opensearch_client, Settings())
    pagination = Pagination(page=page, page_size=size)
    request = scoped_request("ação 日本語", pagination)
    response = asyncio.run(OpenSearchTextSearch(store).search(request))
    assert response.model_dump(mode="json") == {
        "results": [
            {"document_id": document_id, "score": score, "snippet": None, "highlights": []}
            for document_id, score in documents
        ],
        "pagination": {"page": page, "page_size": size, "total": total},
    }
    opensearch_client.search.assert_awaited_once_with(
        index=store.index,
        body=build_text_query(request, timeout_seconds=10),
        params={
            "allow_partial_search_results": "false",
            "preference": "search-service-text",
            "request_timeout": 10,
        },
    )
    opensearch_client.indices.create.assert_not_awaited()


def test_totals_above_default_count_threshold_are_exact() -> None:
    response = convert_search_response(
        engine_response((1, 1.0), total=10001), Pagination(page_size=1)
    )
    assert response.pagination.total == 10001


@pytest.mark.parametrize(
    "error,expected",
    [
        (ConnectionError("N/A", "private-value"), SearchUnavailable),
        (ConnectionTimeout("TIMEOUT", "private-value"), SearchUnavailable),
        (TimeoutError("private-value"), SearchUnavailable),
        (TransportError(500, "private-value"), SearchUnavailable),
        (TransportError(429, "private-value"), SearchUnavailable),
        (RequestError(400, "private-value"), InvalidSearchQuery),
        (NotFoundError(404, "index_not_found_exception"), IndexMissing),
    ],
)
def test_engine_failures_are_not_empty_successes(
    opensearch_client: MagicMock, error: Exception, expected: type[Exception]
) -> None:
    opensearch_client.search.side_effect = error
    backend = OpenSearchTextSearch(OpenSearchStore(opensearch_client, Settings()))
    with pytest.raises(expected) as caught:
        asyncio.run(backend.search(scoped_request()))
    assert "private-value" not in str(caught.value)


@pytest.mark.parametrize(
    "problem",
    [
        "timeout",
        "failed_shard",
        "missing_shard",
        "partial_shards",
        "terminated",
        "approximate_total",
        "missing_total",
        "string_total",
        "negative_total",
        "missing_id",
        "string_id",
        "invalid_id",
        "missing_score",
        "null_score",
        "string_score",
        "infinite_score",
        "negative_score",
        "duplicate",
        "missing_hit",
        "extra_hit",
        "invalid_hits",
        "non_object",
    ],
)
def test_incomplete_or_invalid_engine_output_is_rejected(problem: str) -> None:
    payload: Any = engine_response((123, 2.45))
    hit = payload["hits"]["hits"][0]
    if problem == "timeout":
        payload["timed_out"] = True
    elif problem == "failed_shard":
        payload["_shards"]["failed"] = 1
    elif problem == "missing_shard":
        del payload["_shards"]
    elif problem == "partial_shards":
        payload["_shards"]["total"] = 2
    elif problem == "terminated":
        payload["terminated_early"] = True
    elif problem == "approximate_total":
        payload["hits"]["total"]["relation"] = "gte"
    elif problem == "missing_total":
        del payload["hits"]["total"]
    elif problem == "string_total":
        payload["hits"]["total"]["value"] = "1"
    elif problem == "negative_total":
        payload["hits"]["total"]["value"] = -1
    elif problem == "missing_id":
        del hit["_source"]["document_id"]
    elif problem == "string_id":
        hit["_source"]["document_id"] = "123"
    elif problem == "invalid_id":
        hit["_source"]["document_id"] = 0
    elif problem == "missing_score":
        del hit["_score"]
    elif problem == "null_score":
        hit["_score"] = None
    elif problem == "string_score":
        hit["_score"] = "2.45"
    elif problem == "infinite_score":
        hit["_score"] = float("inf")
    elif problem == "negative_score":
        hit["_score"] = -1
    elif problem == "duplicate":
        payload = engine_response((123, 2.45), (123, 2.45))
    elif problem == "missing_hit":
        payload["hits"]["total"]["value"] = 2
    elif problem == "extra_hit":
        payload["hits"]["total"]["value"] = 0
    elif problem == "invalid_hits":
        payload["hits"]["hits"] = {}
    else:
        payload = []
    with pytest.raises(SearchExecutionFailed):
        convert_search_response(payload, Pagination())


@pytest.mark.parametrize(
    "changes",
    [
        {"filters": {"tag_ids": [1]}},
        {"filters": {"correspondent_ids": [1]}},
        {"filters": {"document_type_ids": [1]}},
        {"filters": {"created_at_from": "2026-01-01T00:00:00Z"}},
        {"filters": {"created_at_to": "2026-01-01T00:00:00Z"}},
        {"query": " \n\t", "filters": {"tag_ids": [1]}},
        {"sort": {"field": "document_id"}},
        {"sort": {"field": "title"}},
        {"sort": {"field": "created_at"}},
        {"sort": {"field": "modified_at"}},
        {"sort": {"field": "relevance", "direction": "asc"}},
        {"authorization_scope": {"allowed_document_ids": [123]}},
    ],
)
def test_use_case_passes_advanced_criteria_to_the_shared_backend(changes: dict[str, Any]) -> None:
    backend = AsyncMock(spec=TextSearch)
    payload = request_payload(authorization_scope={"allowed_document_ids": [123]})
    payload.update(changes)
    request = SearchRequest.model_validate(payload)
    backend.search.return_value = convert_search_response(engine_response((123, 1.0)), Pagination())
    assert asyncio.run(DocumentSearcher(backend)(request)) == backend.search.return_value
    backend.search.assert_awaited_once_with(request)


def test_empty_scope_denies_all_without_querying_engine() -> None:
    backend = AsyncMock(spec=TextSearch)
    request = SearchRequest.model_validate(
        request_payload(pagination={"page": 3, "page_size": 100})
    )
    response = asyncio.run(DocumentSearcher(backend)(request))
    assert response.model_dump() == {
        "results": [],
        "pagination": {"page": 3, "page_size": 100, "total": 0},
    }
    backend.search.assert_not_awaited()


@pytest.mark.parametrize("include_metadata", [False, True])
def test_empty_scope_preserves_requested_generation_and_pagination(
    client: TestClient, opensearch_client: MagicMock, include_metadata: bool
) -> None:
    response = client.post(
        "/internal/v1/search",
        json=request_payload(
            pagination={"page": 1, "page_size": 3},
            include_metadata=include_metadata,
        ),
    )
    assert response.status_code == 200
    expected = {
        "results": [],
        "pagination": {"page": 1, "page_size": 3, "total": 0},
    }
    if include_metadata:
        expected["index_generation"] = "test-generation-0001"
    assert response.json() == expected
    opensearch_client.search.assert_not_awaited()


@pytest.mark.parametrize(
    "changes,status,code",
    [
        ({}, 200, None),
        ({"filters": {"tag_ids": [1]}}, 200, None),
        ({"query": "", "filters": {"tag_ids": [1]}}, 200, None),
        ({"sort": {"field": "title"}}, 200, None),
        ({"query": ""}, 422, "VALIDATION_ERROR"),
        ({"query": " \t\n"}, 422, "VALIDATION_ERROR"),
        ({"query": "a" * 4097}, 422, "VALIDATION_ERROR"),
        ({"query": {"match_all": {}}}, 422, "VALIDATION_ERROR"),
        ({"pagination": {"page": 0}}, 422, "VALIDATION_ERROR"),
        ({"pagination": {"page": True}}, 422, "VALIDATION_ERROR"),
        ({"pagination": {"page_size": 101}}, 422, "VALIDATION_ERROR"),
        ({"pagination": {"page": 101, "page_size": 100}}, 422, "INVALID_SEARCH_QUERY"),
        ({"authorization_scope": {}}, 422, "VALIDATION_ERROR"),
    ],
)
def test_real_http_use_case_fails_closed_and_keeps_the_contract(
    opensearch_client: MagicMock,
    changes: dict[str, Any],
    status: int,
    code: str | None,
    auth_headers: dict[str, str],
) -> None:
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.post("/internal/v1/search", json=request_payload(**changes))
    assert response.status_code == status
    if code is None:
        assert response.json() == {
            "results": [],
            "pagination": {"page": 1, "page_size": 20, "total": 0},
        }
    else:
        error = response.json()["error"]
        assert error["code"] == code
        assert error["details"] is None
        assert error["request_id"] == response.headers["X-Request-ID"]
    opensearch_client.search.assert_not_awaited()


def test_shared_store_and_client_are_wired_for_search(
    opensearch_client: MagicMock, auth_headers: dict[str, str]
) -> None:
    writer, deleter = AsyncMock(), AsyncMock()
    app = create_app(Settings(), index_document=writer, delete_document=deleter)
    searcher = unwrap(app.state.search_documents)
    assert isinstance(searcher, DocumentSearcher)
    assert isinstance(searcher.backend, OpenSearchTextSearch)
    assert searcher.backend.store is app.state.document_store
    assert searcher.backend.store.client is opensearch_client
    with TestClient(app, headers=auth_headers):
        opensearch_client.close.assert_not_awaited()
    opensearch_client.close.assert_awaited_once()
