"""SEARCH-04 integration tests; only use an explicitly supplied disposable cluster."""

import asyncio
import os
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl

from search_service.app import create_app
from search_service.application.documents import DocumentWriter
from search_service.config import Settings
from search_service.contracts import IndexDocumentRequest, Pagination, SearchRequest
from search_service.errors import InvalidSearchQuery, VersionConflict
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.search import OpenSearchTextSearch
from search_service.infrastructure.opensearch.store import OpenSearchStore
from search_service.security import ServiceCredential

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("OPENSEARCH_TEST_URL"), reason="OPENSEARCH_TEST_URL is not configured"
    ),
]


def scoped_request(text: str, pagination: Pagination | None = None) -> SearchRequest:
    return SearchRequest.model_validate(
        {
            "query": text,
            "pagination": (pagination or Pagination()).model_dump(),
            "authorization_scope": {"allowed_document_ids": list(range(1, 131))},
        }
    )


@pytest.fixture
def text_cluster_settings(
    monkeypatch: pytest.MonkeyPatch, opensearch_test_connection: dict[str, Any]
) -> Iterator[Settings]:
    monkeypatch.setattr("search_service.app.create_client", create_client)
    settings = Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index=f"test-search04-{uuid4().hex}",
        opensearch_timeout_seconds=5,
        opensearch_max_retries=0,
        **opensearch_test_connection,
    )
    yield settings

    async def cleanup() -> None:
        assert settings.opensearch_index.startswith("test-search04-")
        client = create_client(settings)
        try:
            await client.indices.delete(index=settings.opensearch_index, params={"ignore": 404})
        finally:
            await client.close()

    asyncio.run(cleanup())


def test_real_text_fields_relevance_unicode_updates_and_tombstones(
    text_cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(create_client(text_cluster_settings), text_cluster_settings)
        writer, search = DocumentWriter(store), OpenSearchTextSearch(store)
        base = IndexDocumentRequest.model_validate(document_payload)
        documents = {
            123: ("Contrato", "arquivo"),
            124: ("Arquivo", "Contrato"),
            125: ("Contrato", "Contrato"),
            126: ("Relatório de ação", "Pagamento café 日本語"),
            127: ("Outro", "sem correspondência"),
            128: ("Arquivo extenso", "preenchimento " * 20_000 + "fimocr"),
            129: ("Contrato removido", "Contrato"),
            130: ("antigounico", "arquivo"),
        }
        try:
            for document_id, (title, content) in documents.items():
                await writer.index(
                    document_id, base.model_copy(update={"title": title, "content": content})
                )
            await writer.delete(129, 16)
            with pytest.raises(VersionConflict):
                await writer.index(129, base)
            await writer.index(
                130, base.model_copy(update={"title": "novounico", "source_version": 16})
            )
            with pytest.raises(VersionConflict):
                await writer.index(130, base.model_copy(update={"title": "antigounico"}))

            for query, expected in [
                ("contrato", {123, 124, 125}),
                ("AÇÃO", {126}),
                ("acao", {126}),
                ("CAFE", {126}),
                ("日本語", {126}),
                ("ação café", {126}),
                ("fimocr", {128}),
                ("sem correspondência", {127}),
                ("inexistente", set()),
                ("antigounico", set()),
                ("novounico", {130}),
                ("*:*", set()),
                ("()[]{}^~?!", set()),
                ('title:(*) OR *:* "contrato"', {123, 124, 125}),
            ]:
                response = await search.search(scoped_request(query))
                ids = [result.document_id for result in response.results]
                assert set(ids) == expected, query
                assert len(ids) == len(set(ids)) == response.pagination.total
                assert all(result.highlights for result in response.results)
                assert all(result.snippet for result in response.results)
                scores = [result.score for result in response.results if result.score is not None]
                assert len(scores) == len(response.results)
                assert all(score >= 0 for score in scores)
                assert scores == sorted(scores, reverse=True)

            ranked = await search.search(scoped_request("contrato"))
            ranked_ids = [result.document_id for result in ranked.results]
            # Identical one-token fields isolate title boosting and multi-field scoring.
            assert ranked_ids.index(125) < ranked_ids.index(123) < ranked_ids.index(124)
            again = await search.search(scoped_request("contrato"))
            assert again == ranked
            assert all(result.document_id != 129 for result in ranked.results)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_real_numeric_tie_breaking_and_stable_engine_pagination(
    text_cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(create_client(text_cluster_settings), text_cluster_settings)
        writer, search = DocumentWriter(store), OpenSearchTextSearch(store)
        document = IndexDocumentRequest.model_validate(
            {**document_payload, "title": "empate", "content": "empate"}
        )
        try:
            # Intentionally index in a different order, including IDs whose lexicographic
            # order differs from their numeric order and a persistent tombstone.
            for document_id in [50, 30, 10, 40, 2]:
                await writer.index(document_id, document)
            await writer.delete(30, 16)
            pages = []
            for page, expected in [(1, [2, 10]), (2, [40, 50]), (3, [])]:
                pagination = Pagination(page=page, page_size=2)
                response = await search.search(scoped_request("empate", pagination))
                assert [result.document_id for result in response.results] == expected
                assert response.pagination.total == 4
                assert response.pagination.page == page
                assert response == await search.search(scoped_request("empate", pagination))
                pages.extend(response.results)
            assert len({result.document_id for result in pages}) == 4
            assert len({result.score for result in pages}) == 1
            last = await search.search(
                scoped_request("empate", Pagination(page=100, page_size=100))
            )
            assert last.results == [] and last.pagination.total == 4
            with pytest.raises(InvalidSearchQuery):
                await search.search(scoped_request("empate", Pagination(page=101, page_size=100)))
        finally:
            await store.close()

    asyncio.run(exercise())


def test_real_http_enforces_scopes_without_disclosing_indexed_documents(
    text_cluster_settings: Settings, document_payload: dict[str, Any], auth_headers: dict[str, str]
) -> None:
    with TestClient(create_app(text_cluster_settings), headers=auth_headers) as client:
        assert (
            client.put("/internal/v1/index/documents/123", json=document_payload).status_code == 200
        )
        response = client.post(
            "/internal/v1/search",
            json={"query": "contrato", "authorization_scope": {"allowed_document_ids": [123]}},
        )
        assert response.status_code == 200
        assert [hit["document_id"] for hit in response.json()["results"]] == [123]
        assert response.json()["pagination"]["total"] == 1
        forbidden = client.post(
            "/internal/v1/search",
            json={"query": "contrato", "authorization_scope": {"allowed_document_ids": [124]}},
        )
        assert forbidden.status_code == 200
        assert forbidden.json()["results"] == []
        assert forbidden.json()["pagination"]["total"] == 0
        empty = client.post(
            "/internal/v1/search",
            json={"query": "contrato", "authorization_scope": {"allowed_document_ids": []}},
        )
        assert empty.status_code == 200
        assert empty.json() == {
            "results": [],
            "pagination": {"page": 1, "page_size": 20, "total": 0},
        }


def test_real_m2m_permissions_and_scopes_protect_documents_and_highlights(
    text_cluster_settings: Settings,
    document_payload: dict[str, Any],
    auth_headers: dict[str, str],
    service_credentials: dict[str, ServiceCredential],
) -> None:
    with TestClient(create_app(text_cluster_settings), headers=auth_headers) as client:
        for document_id, marker in [(123, "public-marker"), (124, "forbidden-ocr-marker")]:
            assert (
                client.put(
                    f"/internal/v1/index/documents/{document_id}",
                    json={
                        **document_payload,
                        "title": f"contract {marker}",
                        "content": f"contract {marker}",
                    },
                ).status_code
                == 200
            )
        reader = {
            "Authorization": f"Bearer {service_credentials['reader'].token.get_secret_value()}"
        }
        indexer = {
            "Authorization": f"Bearer {service_credentials['indexer'].token.get_secret_value()}"
        }
        query = {"query": "contract", "authorization_scope": {"allowed_document_ids": [123]}}
        for headers, expected in [({"Authorization": ""}, 401), (indexer, 403)]:
            assert (
                client.post("/internal/v1/search", json=query, headers=headers).status_code
                == expected
            )
        for headers, expected in [({"Authorization": ""}, 401), (reader, 403)]:
            assert (
                client.put(
                    "/internal/v1/index/documents/125", json=document_payload, headers=headers
                ).status_code
                == expected
            )
            assert (
                client.delete(
                    "/internal/v1/index/documents/123?source_version=16", headers=headers
                ).status_code
                == expected
            )
        authorized = client.post(
            "/internal/v1/search?admin=true&all=true",
            json={
                **query,
                "pagination": {"page": 1, "page_size": 1},
            },
            headers=reader,
        )
        assert authorized.status_code == 200
        assert authorized.json()["pagination"]["total"] == 1
        assert [hit["document_id"] for hit in authorized.json()["results"]] == [123]
        assert "forbidden-ocr-marker" not in authorized.text
        assert authorized.json()["results"][0]["highlights"]
        missing = client.post("/internal/v1/search", json={"query": "contract"}, headers=reader)
        assert missing.status_code == 422
        empty = client.post(
            "/internal/v1/search",
            json={
                **query,
                "authorization_scope": {"allowed_document_ids": []},
            },
            headers=reader,
        )
        assert empty.status_code == 200
        assert empty.json()["results"] == [] and empty.json()["pagination"]["total"] == 0
        unchanged = client.post(
            "/internal/v1/search",
            json={
                **query,
                "authorization_scope": {"allowed_document_ids": [123, 124, 125]},
            },
        )
        assert unchanged.json()["pagination"]["total"] == 2
        assert {hit["document_id"] for hit in unchanged.json()["results"]} == {123, 124}
