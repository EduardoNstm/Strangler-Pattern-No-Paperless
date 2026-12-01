"""SEARCH-06 real OpenSearch passages, safety and unchanged search semantics."""

import asyncio
import os
import unicodedata
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl

from search_service.app import create_app
from search_service.application.documents import DocumentWriter
from search_service.config import Settings
from search_service.contracts import IndexDocumentRequest, SearchRequest, SearchResponse
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.query import build_text_query
from search_service.infrastructure.opensearch.search import OpenSearchTextSearch
from search_service.infrastructure.opensearch.store import OpenSearchStore
from search_service.security import ServiceCredential

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("OPENSEARCH_TEST_URL"), reason="OPENSEARCH_TEST_URL is not configured"
    ),
]

FILLER = "texto neutro. " * 90
DOCUMENTS = {
    1: ("Arquivo começo", "contrato no início. " + FILLER),
    2: ("Arquivo meio", FILLER + "contrato no meio. " + FILLER),
    3: ("Arquivo fim", FILLER + "contrato no fim."),
    4: ("Arquivo repetido", "contrato e CONTRATO com prestação de serviços."),
    5: ("Contrato no título", ""),
    6: ("Contrato em ambos", "contrato no OCR."),
    7: ("Relatório acentuado", "😀 📄 AÇÃO, CAfÉ e cafe\u0301; 日本語."),
    8: (
        "Arquivo HTML",
        '<script>alert("contrato")</script> <img src=x onerror="evil()"> '
        "&lt;script&gt; & <search-hit>falso</search-hit>",
    ),
    9: ("Sem conteúdo", ""),
    10: (
        "Vários fragmentos",
        "contrato início. " + FILLER + "contrato meio. " + FILLER + "contrato fim.",
    ),
    11: ("Privado contrato", "contrato segredo-exclusivo-nunca-retornar"),
    12: ("Excluído contrato", "contrato documento excluído"),
    13: ("Arquivo extenso", "inicioextenso " + "preenchimento " * 90_000 + " limitefinal"),
    14: ("Arquivo número 7", "contrato sem o numeral do filtro"),
}
ALLOWED_IDS = [i for i in DOCUMENTS if i != 11]


@pytest.fixture(scope="module")
def highlight_settings(
    service_credentials: dict[str, ServiceCredential],
    opensearch_test_connection: dict[str, Any],
) -> Iterator[Settings]:
    settings = Settings(
        environment="test",
        service_credentials=service_credentials,
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index=f"test-search06-{uuid4().hex}",
        opensearch_timeout_seconds=10,
        opensearch_max_retries=0,
        snippet_fragment_size=96,
        snippet_max_fragments=3,
        **opensearch_test_connection,
    )

    async def seed() -> None:
        store = OpenSearchStore(create_client(settings), settings)
        writer = DocumentWriter(store)
        try:
            for document_id, (title, content) in DOCUMENTS.items():
                document = IndexDocumentRequest(
                    title=title,
                    content=content,
                    created_at=datetime(2026, 1, document_id, tzinfo=UTC),
                    modified_at=datetime(2026, 1, document_id, tzinfo=UTC),
                    document_type_id=3,
                    correspondent_id=None,
                    owner_id=None,
                    tag_ids=[7],
                    source_version=1,
                )
                await writer.index(document_id, document)
            await writer.delete(12, 2)
        finally:
            await store.close()

    try:
        asyncio.run(seed())
        yield settings
    finally:

        async def cleanup() -> None:
            assert settings.opensearch_index.startswith("test-search06-")
            client = create_client(settings)
            try:
                await client.indices.delete(index=settings.opensearch_index, params={"ignore": 404})
            finally:
                await client.close()

        asyncio.run(cleanup())


@pytest.fixture
def highlight_client(
    monkeypatch: pytest.MonkeyPatch, highlight_settings: Settings, auth_headers: dict[str, str]
) -> Iterator[TestClient]:
    monkeypatch.setattr("search_service.app.create_client", create_client)
    with TestClient(create_app(highlight_settings), headers=auth_headers) as client:
        yield client


def criteria(**changes: Any) -> SearchRequest:
    return SearchRequest.model_validate(
        {
            "query": "contrato",
            "authorization_scope": {"allowed_document_ids": ALLOWED_IDS},
            **changes,
        }
    )


def search(client: TestClient, **changes: Any) -> SearchResponse:
    response = client.post("/internal/v1/search", json=criteria(**changes).model_dump(mode="json"))
    assert response.status_code == 200, response.text
    return SearchResponse.model_validate_json(response.content)


def normalize(text: str) -> str:
    return "".join(
        character
        for character in unicodedata.normalize("NFD", text.casefold())
        if not unicodedata.combining(character)
    )


def test_real_passages_at_start_middle_end_multiple_terms_and_empty_ocr(
    highlight_client: TestClient,
) -> None:
    response = search(highlight_client, sort={"field": "document_id", "direction": "asc"})
    assert [hit.document_id for hit in response.results] == [1, 2, 3, 4, 5, 6, 8, 10, 14]
    for hit in response.results:
        assert hit.snippet and hit.highlights
        assert hit.snippet == hit.highlights[0].fragment
        assert len(hit.highlights) <= 3
        for highlight in hit.highlights:
            title, content = DOCUMENTS[hit.document_id]
            source = title if highlight.field == "title" else content
            assert highlight.fragment in source
            assert len(highlight.fragment) <= 96
            assert highlight.spans
            assert all(
                normalize(highlight.fragment[span.start : span.end]) == "contrato"
                for span in highlight.spans
            )
    hits = {hit.document_id: hit for hit in response.results}
    assert {h.field for h in hits[5].highlights} == {"title"}
    assert {h.field for h in hits[6].highlights} == {"content", "title"}
    assert hits[6].highlights[0].field == "content"
    assert len(hits[4].highlights[0].spans) == 2
    assert len([h for h in hits[10].highlights if h.field == "content"]) >= 2

    multiple = search(highlight_client, query="contrato prestacao")
    repeated = next(hit for hit in multiple.results if hit.document_id == 4)
    terms = {normalize(h.fragment[s.start : s.end]) for h in repeated.highlights for s in h.spans}
    assert terms == {"contrato", "prestacao"}


def test_real_accents_capitalization_unicode_and_untrusted_html(
    highlight_client: TestClient,
) -> None:
    for query, expected in [("acao", {"acao"}), ("CAFE", {"cafe"}), ("日本語", {"日", "本", "語"})]:
        response = search(highlight_client, query=query)
        assert [hit.document_id for hit in response.results] == [7]
        assert response.results[0].highlights
        terms = set()
        for highlight in response.results[0].highlights:
            for span in highlight.spans:
                terms.add(normalize(highlight.fragment[span.start : span.end]))
                assert 0 <= span.start < span.end <= len(highlight.fragment)
        assert terms == expected
        if query == "acao":
            # Two supplementary-plane symbols before the match count as one code point each.
            assert response.results[0].highlights[0].spans[0].start == 4
        response.model_dump_json().encode("utf-8")

    response = search(highlight_client, authorization_scope={"allowed_document_ids": [8]})
    hit = response.results[0]
    assert hit.snippet and '<script>alert("contrato")</script>' in hit.snippet
    assert all(h.field == "content" for h in hit.highlights)
    for highlight in hit.highlights:
        assert highlight.fragment in DOCUMENTS[8][1]
        assert [highlight.fragment[s.start : s.end] for s in highlight.spans] == ["contrato"]
    # A literal marker in OCR remains document text and cannot create an extra span.
    forged = search(highlight_client, query="falso")
    assert [hit.document_id for hit in forged.results] == [8]
    assert all(
        h.fragment[s.start : s.end] == "falso"
        for h in forged.results[0].highlights
        for s in h.spans
    )


def test_real_filter_only_scopes_pages_and_analysis_limit(highlight_client: TestClient) -> None:
    filtered = search(highlight_client, query="", filters={"tag_ids": [7]})
    assert filtered.pagination.total == len(ALLOWED_IDS) - 1  # Persistent tombstone excluded.
    assert all(hit.snippet is None and hit.highlights == [] for hit in filtered.results)
    assert 9 in [hit.document_id for hit in filtered.results]

    changes = {
        "filters": {"tag_ids": [7], "document_type_ids": [3]},
        "sort": {"field": "document_id", "direction": "asc"},
    }
    all_results = search(highlight_client, **changes)
    pages = []
    for page in range(1, 7):
        result = search(highlight_client, pagination={"page": page, "page_size": 2}, **changes)
        assert result.pagination.total == all_results.pagination.total
        assert result.results == all_results.results[(page - 1) * 2 : page * 2]
        pages.extend(result.results)
    assert pages == all_results.results
    assert 11 not in [hit.document_id for hit in pages]
    assert "segredo-exclusivo" not in all_results.model_dump_json()
    for allowed in ([], [11_000], [12]):
        denied = search(highlight_client, authorization_scope={"allowed_document_ids": allowed})
        assert denied.results == [] and denied.pagination.total == 0
    scoped = search(highlight_client, authorization_scope={"allowed_document_ids": [2, 5, 8]})
    assert {hit.document_id for hit in scoped.results} == {2, 5, 8}
    assert scoped.pagination.total == 3
    # Matching beyond the native reanalysis budget still returns a valid search hit.
    long = search(highlight_client, query="limitefinal")
    assert [hit.document_id for hit in long.results] == [13]
    assert long.results[0].snippet is None and long.results[0].highlights == []


def test_real_highlights_leave_native_ranking_sorting_totals_and_pages_unchanged(
    highlight_settings: Settings,
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(create_client(highlight_settings), highlight_settings)
        backend = OpenSearchTextSearch(store)
        try:
            for field in ["relevance", "title", "created_at"]:
                for page in [1, 2, 5]:
                    request = criteria(
                        filters={"tag_ids": [7]},
                        sort={"field": field, "direction": "desc"},
                        pagination={"page": page, "page_size": 2},
                    )
                    result = await backend.search(request)
                    baseline_query = build_text_query(request, timeout_seconds=10)
                    del baseline_query["highlight"]
                    baseline = await store.client.search(
                        index=store.alias,
                        body=baseline_query,
                        params={"preference": "search-service-text"},
                    )
                    assert [(hit.document_id, hit.score) for hit in result.results] == [
                        (hit["_source"]["document_id"], hit["_score"])
                        for hit in baseline["hits"]["hits"]
                    ]
                    assert result.pagination.total == baseline["hits"]["total"]["value"]
        finally:
            await store.close()

    asyncio.run(exercise())
