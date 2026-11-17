"""SEARCH-06 native query, safe conversion, Unicode, limits and HTTP contract checks."""

import asyncio
from html import escape
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from openapi_schema_validator import OAS31Validator
from opensearchpy import TransportError
from pydantic import ValidationError

from search_service.app import create_app
from search_service.config import Settings
from search_service.contracts import Pagination, SearchRequest, SearchResponse
from search_service.errors import SearchExecutionFailed, SearchUnavailable
from search_service.infrastructure.opensearch.highlights import (
    MAX_ANALYZER_OFFSET,
    MAX_PRESENTATION_BYTES,
    MAX_RAW_FRAGMENT_CHARACTERS,
    POST_TAG,
    PRE_TAG,
    HighlightOptions,
    convert_highlights,
)
from search_service.infrastructure.opensearch.query import build_text_query
from search_service.infrastructure.opensearch.results import convert_search_response
from search_service.infrastructure.opensearch.search import OpenSearchTextSearch
from search_service.infrastructure.opensearch.store import OpenSearchStore


def mark(text: str) -> str:
    return PRE_TAG + escape(text) + POST_TAG


def request(**changes: Any) -> SearchRequest:
    return SearchRequest.model_validate(
        {
            "query": "contrato",
            "authorization_scope": {"allowed_document_ids": [123]},
            **changes,
        }
    )


def engine_response(highlight: object) -> dict[str, Any]:
    return {
        "timed_out": False,
        "_shards": {"total": 1, "successful": 1, "failed": 0},
        "hits": {
            "total": {"value": 1, "relation": "eq"},
            "hits": [
                {
                    "_source": {"document_id": 123, "content": "private-source"},
                    "_score": 1.25,
                    "highlight": highlight,
                }
            ],
        },
    }


def test_native_highlighter_uses_exact_text_clause_without_filter_terms() -> None:
    body = build_text_query(
        request(filters={"tag_ids": [7], "document_type_ids": [3]}), timeout_seconds=2
    )
    highlight = body["highlight"]
    assert highlight["highlight_query"] == body["query"]["bool"]["must"][0]
    assert "filter" not in highlight["highlight_query"]
    assert highlight["type"] == "unified"
    assert highlight["encoder"] == "html"
    assert highlight["pre_tags"] == [PRE_TAG]
    assert highlight["post_tags"] == [POST_TAG]
    assert highlight["require_field_match"] is True
    assert highlight["no_match_size"] == 0
    assert highlight["order"] == "score"
    assert highlight["max_analyzer_offset"] == MAX_ANALYZER_OFFSET
    assert highlight["fragment_size"] == 240
    assert highlight["number_of_fragments"] == 3
    assert highlight["fields"] == {"content": {}, "title": {"number_of_fragments": 1}}
    assert body["_source"] == ["document_id"]


@pytest.mark.parametrize("query", ["", " \t\n"])
def test_filter_only_query_never_requests_or_accepts_highlights(
    opensearch_client: MagicMock, query: str
) -> None:
    criteria = request(query=query, filters={"tag_ids": [7]})
    assert "highlight" not in build_text_query(criteria, timeout_seconds=2)
    opensearch_client.search.side_effect = None
    opensearch_client.search.return_value = engine_response({"content": [mark("7")]})
    result = asyncio.run(
        OpenSearchTextSearch(OpenSearchStore(opensearch_client, Settings())).search(criteria)
    ).results[0]
    assert result.snippet is None and result.highlights == []


@pytest.mark.parametrize(
    "raw,plain,terms",
    [
        (mark("Contrato") + " relevante", "Contrato relevante", ["Contrato"]),
        (mark("Contrato") + " e " + mark("fatura"), "Contrato e fatura", ["Contrato", "fatura"]),
        (mark("Contrato") + " " + mark("Contrato"), "Contrato Contrato", ["Contrato", "Contrato"]),
        ("📄 😀 " + mark("AÇÃO") + " café 日本語", "📄 😀 AÇÃO café 日本語", ["AÇÃO"]),
        ("👩‍💻 " + mark("cafe\u0301") + " 日本語", "👩‍💻 cafe\u0301 日本語", ["cafe\u0301"]),
        (mark("CAfÉ"), "CAfÉ", ["CAfÉ"]),
        (mark("日本語"), "日本語", ["日本語"]),
        ("&amp; &lt; " + mark("ação") + " &#x1F600;", "& < ação 😀", ["ação"]),
    ],
)
def test_native_matches_convert_to_plain_text_and_code_point_spans(
    raw: str, plain: str, terms: list[str]
) -> None:
    highlights = convert_highlights({"content": [raw]}, HighlightOptions())
    assert len(highlights) == 1
    highlight = highlights[0]
    assert highlight.field == "content"
    assert highlight.fragment == plain
    assert [plain[span.start : span.end] for span in highlight.spans] == terms
    assert all(0 <= span.start < span.end <= len(plain) for span in highlight.spans)
    restored = SearchResponse.model_validate_json(
        convert_search_response(engine_response({"content": [raw]}), Pagination()).model_dump_json()
    )
    assert restored.results[0].highlights == highlights


@pytest.mark.parametrize(
    "document",
    [
        '<script>alert("contrato")</script>',
        '<img src=x onerror="alert(1)"> contrato & texto',
        "<search-hit>contrato</search-hit> &lt;script&gt; &amp;",
        '<em onclick="evil()">contrato</em>',
    ],
)
def test_document_markup_is_literal_text_and_cannot_forge_native_markers(document: str) -> None:
    prefix, suffix = document.split("contrato", 1)
    raw = escape(prefix) + mark("contrato") + escape(suffix)
    result = convert_search_response(engine_response({"content": [raw]}), Pagination()).results[0]
    assert result.snippet == document
    assert result.highlights[0].fragment == document
    span = result.highlights[0].spans[0]
    assert document[span.start : span.end] == "contrato"
    assert len(result.highlights[0].spans) == 1


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        {"content": []},
        {"content": [""]},
        {"content": ["sem match"]},
        {"metadata": [mark("contrato")]},
    ],
)
def test_absent_or_ineligible_fragments_have_no_source_fallback(raw: object) -> None:
    result = convert_search_response(engine_response(raw), Pagination()).results[0]
    assert result.document_id == 123
    assert result.score == 1.25
    assert result.snippet is None and result.highlights == []
    assert "private-source" not in result.model_dump_json()


@pytest.mark.parametrize(
    "raw",
    [
        [],
        "private-value",
        123,
        {"content": "private-value"},
        {"content": [None, 4, {"private-value": True}]},
        {"content": [PRE_TAG + "private-value"]},
        {"content": ["private-value" + POST_TAG]},
        {"content": [PRE_TAG + PRE_TAG + "private-value" + POST_TAG + POST_TAG]},
        {"content": [PRE_TAG + POST_TAG]},
        {"content": ["<script>private-value</script>" + mark("contrato")]},
        {"content": [mark("contrato") + "<em>private-value</em>"]},
        {"content": [mark("contrato") + "\ud800private-value"]},
        {"content": ["x" * MAX_RAW_FRAGMENT_CHARACTERS + mark("private-value")]},
    ],
)
def test_malformed_highlighter_output_preserves_hit_without_logging_text(
    raw: object, caplog: pytest.LogCaptureFixture
) -> None:
    result = convert_search_response(engine_response(raw), Pagination()).results[0]
    assert result.snippet is None and result.highlights == []
    assert result.document_id == 123 and result.score == 1.25
    assert "Discarded invalid search highlights" in caplog.text
    assert "private-value" not in caplog.text
    assert "private-source" not in caplog.text


def test_invalid_field_does_not_discard_a_valid_title_fragment() -> None:
    result = convert_search_response(
        engine_response({"content": [PRE_TAG], "title": [mark("Contrato")]}), Pagination()
    ).results[0]
    assert result.snippet == "Contrato"
    assert [highlight.field for highlight in result.highlights] == ["title"]


def test_ocr_priority_fragment_count_and_deduplication() -> None:
    response = engine_response(
        {
            "title": [mark("Contrato título")],
            "content": [mark("contrato 1"), mark("contrato 1"), mark("contrato 2")],
        }
    )
    result = convert_search_response(response, Pagination()).results[0]
    assert result.snippet == "contrato 1"
    assert [(h.field, h.fragment) for h in result.highlights] == [
        ("content", "contrato 1"),
        ("content", "contrato 2"),
        ("title", "Contrato título"),
    ]
    limited = convert_search_response(
        response, Pagination(), highlight_options=HighlightOptions(max_fragments=1)
    ).results[0]
    assert len(limited.highlights) == 1 and limited.highlights[0].field == "content"


@pytest.mark.parametrize("before,after", [(0, 1000), (500, 500), (1000, 0)])
def test_native_oversized_fragment_is_capped_around_a_complete_unicode_match(
    before: int, after: int
) -> None:
    raw = "😀 " * before + mark("AÇÃO") + " 日本語" * after
    highlight = convert_highlights({"content": [raw]}, HighlightOptions(fragment_size=32))[0]
    assert len(highlight.fragment) <= 32
    assert [highlight.fragment[s.start : s.end] for s in highlight.spans] == ["AÇÃO"]
    highlight.fragment.encode("utf-8")


def test_match_longer_than_cap_is_omitted_without_partial_highlights() -> None:
    assert (
        convert_highlights({"content": [mark("a" * 33)]}, HighlightOptions(fragment_size=32)) == []
    )
    converted = convert_highlights(
        {"content": [mark("a" * 33) + " e " + mark("ação")]},
        HighlightOptions(fragment_size=32),
    )[0]
    assert [converted.fragment[s.start : s.end] for s in converted.spans] == ["ação"]


def test_page_presentation_byte_budget_does_not_change_hits_scores_or_pagination() -> None:
    raw = {"content": [f"{i} " + (mark("a") + " ") * 499 for i in range(5)]}
    response = engine_response(raw)
    original = response["hits"]["hits"][0]
    response["hits"]["hits"] = [{**original, "_source": {"document_id": i + 1}} for i in range(100)]
    response["hits"]["total"]["value"] = 100
    result = convert_search_response(
        response,
        Pagination(page_size=100),
        highlight_options=HighlightOptions(fragment_size=1000, max_fragments=5),
    )
    assert [hit.document_id for hit in result.results] == list(range(1, 101))
    assert all(hit.score == 1.25 for hit in result.results)
    assert result.pagination.total == 100
    assert result.results[0].highlights
    assert result.results[-1].highlights == []
    assert len(result.model_dump_json().encode("utf-8")) < MAX_PRESENTATION_BYTES + 16_384


def test_adapter_applies_settings_and_executes_one_search(opensearch_client: MagicMock) -> None:
    opensearch_client.search.side_effect = None
    opensearch_client.search.return_value = engine_response({"content": [mark("contrato")]})
    settings = Settings(snippet_fragment_size=64, snippet_max_fragments=2)
    search = OpenSearchTextSearch(OpenSearchStore(opensearch_client, settings))
    result = asyncio.run(search.search(request()))
    assert result.results[0].snippet == "contrato"
    assert opensearch_client.search.await_count == 1
    body = opensearch_client.search.call_args.kwargs["body"]
    assert body["highlight"]["fragment_size"] == 64
    assert body["highlight"]["number_of_fragments"] == 2
    opensearch_client.get.assert_not_awaited()


def test_highlighter_engine_failure_is_not_an_empty_success(opensearch_client: MagicMock) -> None:
    opensearch_client.search.side_effect = TransportError(500, "private-value")
    search = OpenSearchTextSearch(OpenSearchStore(opensearch_client, Settings()))
    with pytest.raises(SearchUnavailable):
        asyncio.run(search.search(request()))
    partial = engine_response({"content": [mark("contrato")]})
    partial["_shards"]["failed"] = 1
    with pytest.raises(SearchExecutionFailed):
        convert_search_response(partial, Pagination())


def test_http_unicode_highlights_serialize_and_match_openapi(
    opensearch_client: MagicMock, auth_headers: dict[str, str]
) -> None:
    raw = escape('😀 <script>alert("') + mark("AÇÃO") + escape('")</script> &lt;')
    opensearch_client.search.side_effect = None
    opensearch_client.search.return_value = engine_response({"content": [raw]})
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.post("/internal/v1/search", json=request(query="acao").model_dump())
        assert response.status_code == 200
        spec = client.get("/internal/v1/openapi.json").json()
    schema = spec["paths"]["/internal/v1/search"]["post"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    OAS31Validator({**schema, "components": spec["components"]}).validate(response.json())
    result = SearchResponse.model_validate_json(response.content).results[0]
    highlight = result.highlights[0]
    span = highlight.spans[0]
    assert highlight.fragment[span.start : span.end] == "AÇÃO"
    assert result.snippet == '😀 <script>alert("AÇÃO")</script> &lt;'
    assert PRE_TAG not in response.text and "private-source" not in response.text


@pytest.mark.parametrize(
    "name,value",
    [
        ("SNIPPET_FRAGMENT_SIZE", "31"),
        ("SNIPPET_FRAGMENT_SIZE", "1001"),
        ("SNIPPET_MAX_FRAGMENTS", "0"),
        ("SNIPPET_MAX_FRAGMENTS", "6"),
    ],
)
def test_invalid_snippet_limits_fail_at_configuration(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(f"SEARCH_{name}", value)
    with pytest.raises(ValidationError):
        Settings()


def test_snippet_limits_are_configurable_in_existing_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SEARCH_SNIPPET_FRAGMENT_SIZE", "128")
    monkeypatch.setenv("SEARCH_SNIPPET_MAX_FRAGMENTS", "2")
    settings = Settings()
    assert settings.snippet_fragment_size == 128
    assert settings.snippet_max_fragments == 2
