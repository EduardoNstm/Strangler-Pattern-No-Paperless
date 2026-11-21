import json
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from search_service.contracts import (
    AuthorizationScope,
    ErrorResponse,
    Highlight,
    HighlightSpan,
    IndexDocumentRequest,
    IndexDocumentResponse,
    Pagination,
    ResultPagination,
    SearchRequest,
    SearchResponse,
    SearchResult,
)

pytestmark = pytest.mark.contract


def test_document_round_trip(document_payload: dict[str, Any]) -> None:
    document = IndexDocumentRequest.model_validate(document_payload)
    assert document.model_dump(mode="json") == document_payload
    assert document.created_at == datetime(2026, 11, 17, 12, tzinfo=UTC)
    assert IndexDocumentRequest.model_validate_json(document.model_dump_json()) == document


def test_document_explicit_nulls_and_empty_ocr(document_payload: dict[str, Any]) -> None:
    for name in ("correspondent_id", "document_type_id", "owner_id", "tag_ids"):
        document_payload[name] = [] if name == "tag_ids" else None
    document_payload["content"] = ""
    document = IndexDocumentRequest.model_validate(document_payload)
    assert document.content == ""
    assert document.correspondent_id is None
    assert document.document_type_id is None
    assert document.owner_id is None
    assert document.tag_ids == []


def test_document_preserves_text_and_timezone(document_payload: dict[str, Any]) -> None:
    document_payload.update(
        title="  Título 日本語 😀  ",
        content="  OCR\n\t<script>document text</script>  ",
        created_at="2026-11-17T09:00:00.123456-03:00",
    )
    document = IndexDocumentRequest.model_validate(document_payload)
    assert document.model_dump(mode="json") == document_payload


@pytest.mark.parametrize("field", ["created_at", "modified_at"])
def test_python_datetimes_must_be_aware(document_payload: dict[str, Any], field: str) -> None:
    document_payload[field] = datetime(2026, 11, 17, 12)
    with pytest.raises(ValidationError):
        IndexDocumentRequest.model_validate(document_payload)
    document_payload[field] = datetime(2026, 11, 17, 12, tzinfo=UTC)
    IndexDocumentRequest.model_validate(document_payload)


def test_search_defaults_and_empty_allowlist() -> None:
    request = SearchRequest(
        query="  ação 日本語 😀  ", authorization_scope=AuthorizationScope(allowed_document_ids=[])
    )
    assert request.query == "  ação 日本語 😀  "
    assert request.pagination == Pagination(page=1, page_size=20)
    assert request.sort.field == "relevance"
    assert request.sort.direction == "desc"
    assert not request.filters.has_filters()
    assert request.authorization_scope.allowed_document_ids == []


@pytest.mark.parametrize("query", ["", " ", "\t\n"])
@pytest.mark.parametrize(
    "filters",
    [
        {"correspondent_ids": [12]},
        {"document_type_ids": [3]},
        {"tag_ids": [1]},
        {"created_at_from": "2026-01-01T00:00:00Z"},
        {"created_at_to": "2026-12-31T23:59:59Z"},
    ],
)
def test_filter_only_search(query: str, filters: dict[str, Any]) -> None:
    request = SearchRequest.model_validate(
        {"query": query, "filters": filters, "authorization_scope": {"allowed_document_ids": []}}
    )
    assert request.filters.has_filters()
    assert request.query == query


def test_date_bounds_compare_instants_and_allow_equality(search_payload: dict[str, Any]) -> None:
    search_payload["filters"] = {
        "created_at_from": "2026-01-01T03:00:00+03:00",
        "created_at_to": "2026-01-01T00:00:00Z",
    }
    SearchRequest.model_validate(search_payload)
    search_payload["filters"]["created_at_from"] = "2026-01-01T01:00:00Z"
    with pytest.raises(ValidationError):
        SearchRequest.model_validate(search_payload)


def test_search_response_with_plain_text_highlights() -> None:
    payload = {
        "results": [
            {
                "document_id": 123,
                "score": 2.45,
                "snippet": "Contrato relevante...",
                "highlights": [
                    {
                        "field": "content",
                        "fragment": "😀 Contrato <script>texto</script>",
                        "spans": [{"start": 2, "end": 10}],
                    }
                ],
            }
        ],
        "pagination": {"page": 1, "page_size": 20, "total": 1},
    }
    response = SearchResponse.model_validate(payload)
    assert response.model_dump(mode="json") == payload
    assert json.loads(response.model_dump_json()) == payload
    highlight = response.results[0].highlights[0]
    assert highlight.fragment[highlight.spans[0].start : highlight.spans[0].end] == "Contrato"
    assert SearchResponse.model_validate_json(response.model_dump_json()) == response


def test_result_optional_fields_and_no_matches() -> None:
    assert SearchResult(document_id=123).model_dump() == {
        "document_id": 123,
        "score": None,
        "snippet": None,
        "highlights": [],
    }
    assert SearchResult(document_id=123, snippet="").snippet == ""
    assert SearchResponse(
        results=[], pagination=ResultPagination(page=1, page_size=20, total=0)
    ).model_dump() == {"results": [], "pagination": {"page": 1, "page_size": 20, "total": 0}}


@pytest.mark.parametrize("value", ["2.45", True, float("nan"), float("inf"), -float("inf")])
def test_invalid_scores(value: Any) -> None:
    with pytest.raises(ValidationError):
        SearchResult.model_validate({"document_id": 123, "score": value})


@pytest.mark.parametrize("score", [0, 2, 2.45])
def test_numeric_scores(score: float) -> None:
    assert SearchResult(document_id=123, score=score).score == score


@pytest.mark.parametrize(
    "payload",
    [
        {"start": -1, "end": 2},
        {"start": 2, "end": 2},
        {"start": 3, "end": 2},
        {"start": 0, "end": 0},
        {"start": "0", "end": 2},
        {"start": False, "end": 2},
        {"start": 0, "end": 2.5},
        {"start": 0},
        {"start": 0, "end": 2, "html": "<b>"},
    ],
)
def test_invalid_highlight_spans(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        HighlightSpan.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"field": "content", "fragment": "abc", "spans": [{"start": 0, "end": 4}]},
        {"field": "owner", "fragment": "abc", "spans": []},
        {"field": "content", "fragment": 123, "spans": []},
        {"field": "content", "fragment": "abc", "spans": "abc"},
        {"field": "content", "fragment": "abc"},
    ],
)
def test_invalid_highlights(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Highlight.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"page": 0, "page_size": 20, "total": 0},
        {"page": 1, "page_size": 101, "total": 0},
        {"page": 1, "page_size": 20, "total": -1},
        {"page": 1, "page_size": 20, "total": "1"},
        {"page": 1, "page_size": 20, "total": True},
        {"page": 1, "page_size": 20, "total": 1.5},
        {"total": 0},
    ],
)
def test_invalid_result_pagination(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ResultPagination.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"pagination": {"page": 1, "page_size": 20, "total": 0}},
        {"results": [], "pagination": None},
        {"results": [{"score": 1}], "pagination": {"page": 1, "page_size": 20, "total": 1}},
        {"results": [], "pagination": {"page": 1, "page_size": 20, "total": 0}, "content": "OCR"},
    ],
)
def test_invalid_search_responses(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SearchResponse.model_validate(payload)


def test_upsert_and_error_response_serialization() -> None:
    receipt = {
        "document_id": 123,
        "source_version": 15,
        "status": "completed",
        "payload_checksum": "a" * 64,
        "index_generation": "test-generation-0001",
    }
    assert IndexDocumentResponse.model_validate(receipt).model_dump(mode="json") == receipt
    payload = {
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "Request validation failed.",
            "details": None,
            "request_id": "contract-test",
        }
    }
    assert ErrorResponse.model_validate(payload).model_dump(mode="json") == payload


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "accepted"),
        ("status", "pending"),
        ("source_version", 0),
        ("source_version", True),
        ("source_version", "15"),
        ("payload_checksum", "A" * 64),
        ("payload_checksum", "a" * 63),
        ("index_generation", ""),
        ("index_generation", " "),
        ("index_generation", "generation\n"),
        ("index_generation", None),
    ],
)
def test_unconfirmed_or_invalid_receipts_are_rejected(field: str, value: Any) -> None:
    receipt = {
        "document_id": 123,
        "source_version": 15,
        "status": "completed",
        "payload_checksum": "a" * 64,
        "index_generation": "generation",
    }
    with pytest.raises(ValidationError):
        IndexDocumentResponse.model_validate({**receipt, field: value})


@pytest.mark.parametrize("field", ["title", "content"])
def test_invalid_unicode_is_rejected_before_checksum(
    document_payload: dict[str, Any], field: str
) -> None:
    document_payload[field] = "invalid\ud800"
    with pytest.raises(ValidationError):
        IndexDocumentRequest.model_validate(document_payload)


@pytest.mark.parametrize("field", ["created_at", "modified_at"])
@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_utc_normalization_must_stay_in_supported_range(
    document_payload: dict[str, Any], field: str, timestamp: str
) -> None:
    document_payload[field] = timestamp
    with pytest.raises(ValidationError):
        IndexDocumentRequest.model_validate(document_payload)
