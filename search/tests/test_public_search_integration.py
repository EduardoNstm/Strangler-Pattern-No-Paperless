"""Real OpenSearch checks of the declared internal modes, not Django API equivalence."""

import asyncio
import os
from collections.abc import Iterator
from string import ascii_lowercase
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl
from test_public_search import FIXTURE, request_payload

from search_service.app import create_app
from search_service.application.documents import DocumentWriter
from search_service.application.projections import document_projection
from search_service.config import Settings
from search_service.contracts import IndexDocumentRequest
from search_service.errors import IndexIncompatible
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.schema import index_definition
from search_service.infrastructure.opensearch.store import OpenSearchStore

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("OPENSEARCH_TEST_URL"), reason="OPENSEARCH_TEST_URL missing"
    ),
]


def cluster_settings(connection: dict[str, Any]) -> Settings:
    return Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index=f"test-public-{uuid4().hex}",
        opensearch_timeout_seconds=10,
        opensearch_max_retries=0,
        **connection,
    )


async def cleanup(settings: Settings) -> None:
    assert settings.opensearch_index.startswith("test-public-")
    client = create_client(settings)
    try:
        await client.indices.delete(index=settings.opensearch_index, params={"ignore": 404})
    finally:
        await client.close()


@pytest.fixture
def public_client(
    monkeypatch: pytest.MonkeyPatch,
    document_payload: dict[str, Any],
    auth_headers: dict[str, str],
    opensearch_test_connection: dict[str, Any],
) -> Iterator[TestClient]:
    monkeypatch.setattr("search_service.app.create_client", create_client)
    settings = cluster_settings(opensearch_test_connection)
    try:
        with TestClient(create_app(settings), headers=auth_headers) as client:
            for doc in [
                *FIXTURE["documents"],
                {**FIXTURE["documents"][0], "id": 12},
                {**FIXTURE["documents"][0], "id": 13},
            ]:
                payload = {
                    **document_payload,
                    **{key: value for key, value in doc.items() if key != "id"},
                    "source_version": 1,
                    "correspondent_id": 12 if doc["id"] == 1 else 15,
                    "document_type_id": 3,
                    "tag_ids": [1, 4] if doc["id"] == 1 else [1],
                    "owner_id": 5,
                }
                response = client.put(f"/internal/v1/index/documents/{doc['id']}", json=payload)
                assert response.status_code == 200, response.text
            assert (
                client.delete("/internal/v1/index/documents/12?source_version=2").status_code == 204
            )
            yield client
    finally:
        asyncio.run(cleanup(settings))


def search(client: TestClient, **changes: Any) -> dict[str, Any]:
    payload = {
        "query": "",
        "sort": {"field": "document_id", "direction": "asc"},
        "authorization_scope": {"allowed_document_ids": list(range(1, 13))},
        **changes,
    }
    response = client.post("/internal/v1/search", json=payload)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_real_reference_derived_fixtures_and_public_field_inventory(
    public_client: TestClient,
) -> None:
    for case in FIXTURE["cases"]:
        payload = {"mode": case["mode"], "query": case["query"]}
        if case["mode"] == "advanced":
            payload.update(query="", ast=case["ast"])
        result = search(public_client, **payload)
        assert [hit["document_id"] for hit in result["results"]] == case["expected"], case["name"]
        assert result["pagination"]["total"] == len(case["expected"]), case["name"]
        for hit in result["results"]:
            for highlight in hit["highlights"]:
                assert "<search-hit>" not in highlight["fragment"]
                assert all(
                    0 <= s["start"] < s["end"] <= len(highlight["fragment"])
                    for s in highlight["spans"]
                )

    for field, value, expected in [
        ("document_type", "contrato", [1]),
        ("storage_path", "pessoal", [1]),
        ("original_filename", "ação", [1]),
        ("tag", "urgente", [1]),
        ("checksum", "abc123", [1]),
        ("page_count", 3, [1]),
        ("num_notes", 1, [1]),
        ("created", "2026-11-17", list(range(1, 12))),
        ("modified", "2026-11-17T12:05:00Z", list(range(1, 12))),
        ("added", "2026-02-01T00:00:00Z", [1]),
        ("notes.note", "revisão", [1]),
        ("custom_fields.value", "policy", [1, 2]),
        ("barcodes.format", "CODE128", [1]),
        ("correspondent_id", 12, [1]),
        ("document_type_id", 3, list(range(1, 12))),
        ("tag_ids", 4, [1]),
        ("owner_id", 5, list(range(1, 12))),
        ("storage_path_id", 8, [1]),
    ]:
        payload = request_payload({"op": "term", "field": field, "value": value})
        payload.pop("authorization_scope")
        result = search(public_client, **payload)
        assert [hit["document_id"] for hit in result["results"]] == expected, field

    boundaries = {
        14: "1969-12-31T23:59:59.999999Z",
        15: "2026-01-01T00:00:00.123456Z",
        16: "2026-01-01T00:00:00.123457Z",
        17: "0001-01-01T00:00:00Z",
        18: "9999-12-31T23:59:59.999999Z",
    }
    for doc_id, instant in boundaries.items():
        response = public_client.put(
            f"/internal/v1/index/documents/{doc_id}",
            json={
                "title": "date precision",
                "content": "",
                "created_at": instant,
                "modified_at": instant,
                "correspondent_id": None,
                "document_type_id": None,
                "owner_id": None,
                "tag_ids": [],
                "source_version": 1,
                "public_metadata": {"added": instant},
            },
        )
        assert response.status_code == 200, response.text
    for field in ("modified", "added"):
        for doc_id, instant in boundaries.items():
            result = search(
                public_client,
                **{
                    **request_payload(
                        {"op": "range", "field": field, "gte": instant, "lte": instant}
                    ),
                    "authorization_scope": {"allowed_document_ids": list(boundaries)},
                },
            )
            assert [hit["document_id"] for hit in result["results"]] == [doc_id], (field, instant)
        result = search(
            public_client,
            **{
                **request_payload(
                    {
                        "op": "range",
                        "field": field,
                        "gt": "2026-01-01T00:00:00.123456Z",
                        "lte": "2025-12-31T21:00:00.123457-03:00",
                    }
                ),
                "authorization_scope": {"allowed_document_ids": list(boundaries)},
            },
        )
        assert [hit["document_id"] for hit in result["results"]] == [16]

    for doc_id, checksum in ((21, "literal*star1"), (22, "literal?star2"), (23, "literalXstar3")):
        response = public_client.put(
            f"/internal/v1/index/documents/{doc_id}",
            json={
                "title": "literal identity",
                "content": "",
                "created_at": "2026-01-01T00:00:00Z",
                "modified_at": "2026-01-01T00:00:00Z",
                "correspondent_id": None,
                "document_type_id": None,
                "owner_id": None,
                "tag_ids": [],
                "source_version": 1,
                "public_metadata": {"checksum": checksum},
            },
        )
        assert response.status_code == 200, response.text
    for pattern, expected in (("literal＊star*", [21]), ("literal？star*", [22])):
        result = search(
            public_client,
            **{
                **request_payload({"op": "wildcard", "field": "checksum", "value": pattern}),
                "authorization_scope": {"allowed_document_ids": [21, 22, 23]},
            },
        )
        assert [hit["document_id"] for hit in result["results"]] == expected


def test_real_authorization_filters_sorting_and_pages_in_every_mode(
    public_client: TestClient,
) -> None:
    for mode in ("lexical", "simple", "title", "advanced"):
        payload: dict[str, Any] = {"mode": mode, "query": "contrato"}
        if mode == "advanced":
            payload.update(
                query="",
                ast={
                    "version": 1,
                    "root": {"op": "term", "field": "title", "value": "contrato"},
                },
            )
        for allowed, expected in [([1, 3, 12], [1]), ([3, 12], []), ([], [])]:
            for page in (1, 2):
                result = search(
                    public_client,
                    **payload,
                    filters={"tag_ids": [4]},
                    authorization_scope={"allowed_document_ids": allowed},
                    sort={"field": "title", "direction": "desc"},
                    pagination={"page": page, "page_size": 1},
                )
                assert [hit["document_id"] for hit in result["results"]] == expected[
                    page - 1 : page
                ]
                assert result["pagination"]["total"] == len(expected)
        # Stable pagination and relevance ordering over the already scoped set.
        result = search(
            public_client,
            **payload,
            authorization_scope={"allowed_document_ids": [1, 3, 12]},
            sort={"field": "relevance", "direction": "desc"},
        )
        ranked = [hit["document_id"] for hit in result["results"]]
        assert set(ranked) == {1, 3}
        for page in (1, 2, 3):
            result = search(
                public_client,
                **payload,
                authorization_scope={"allowed_document_ids": [1, 3, 12]},
                sort={"field": "relevance", "direction": "desc"},
                pagination={"page": page, "page_size": 1},
            )
            assert [hit["document_id"] for hit in result["results"]] == ranked[page - 1 : page]
            assert result["pagination"]["total"] == 2


def test_real_v1_index_is_preserved_and_requires_explicit_migration(
    opensearch_test_connection: dict[str, Any],
) -> None:
    settings = cluster_settings(opensearch_test_connection)

    async def exercise() -> None:
        store = OpenSearchStore(create_client(settings), settings)
        definition = index_definition(store.alias)
        definition["mappings"]["_meta"]["search_service_schema"] = 1
        definition["mappings"]["properties"].pop("public_search")
        definition["mappings"]["properties"].pop("public_metadata")
        try:
            await store.client.indices.create(index=store.index, body=definition)
            await store.client.index(
                index=store.index,
                id="1",
                body={
                    "document_id": 1,
                    "source_version": 1,
                    "deleted": False,
                    "title": "preserved",
                },
                params={"refresh": "wait_for"},
            )
            generation = (await store.client.indices.get(index=store.index))[store.index][
                "settings"
            ]["index"]["uuid"]
            with pytest.raises(IndexIncompatible):
                await store.initialize()
            saved = await store.client.get(index=store.index, id="1")
            assert saved["_source"]["title"] == "preserved"
            metadata = (await store.client.indices.get(index=store.index))[store.index]
            assert metadata["settings"]["index"]["uuid"] == generation
            assert metadata["mappings"]["_meta"]["search_service_schema"] == 1
        finally:
            await store.close()
            await cleanup(settings)

    asyncio.run(exercise())


def test_real_mapping_rejects_dynamic_objects_and_fuzzy_does_not_cut_at_50(
    opensearch_test_connection: dict[str, Any],
    document_payload: dict[str, Any],
) -> None:
    from opensearchpy import RequestError

    settings = cluster_settings(opensearch_test_connection)

    async def exercise() -> None:
        store = OpenSearchStore(create_client(settings), settings)
        try:
            await store.initialize()
            for unknown in (
                {"unknown": "x"},
                {"public_metadata": {"unknown": "x"}},
                {"public_search": {"custom_fields": [{"unknown": "x"}]}},
            ):
                with pytest.raises(RequestError):
                    await store.client.index(
                        index=store.index,
                        id="999",
                        body={
                            "document_id": 999,
                            "source_version": 1,
                            "deleted": False,
                            **unknown,
                        },
                    )
            # More than 50 single-edit neighbors expose top-terms truncation if it is introduced.
            bulk: list[dict[str, Any]] = []
            neighbors = sorted(
                {
                    "abcdef"[:position] + letter + "abcdef"[position:]
                    for position in range(7)
                    for letter in ascii_lowercase
                }
            )[:62]
            assert len(set(neighbors)) == 62
            for i, neighbor in enumerate(neighbors):
                bulk.append({"index": {"_index": store.index, "_id": str(i + 1)}})
                bulk.append(
                    document_projection(
                        i + 1,
                        IndexDocumentRequest.model_validate(
                            {
                                **document_payload,
                                "title": neighbor,
                                "content": "",
                            }
                        ),
                    )
                )
            response = await store.client.bulk(body=bulk, params={"refresh": "wait_for"})
            assert response["errors"] is False
            from search_service.contracts import SearchRequest
            from search_service.infrastructure.opensearch.search import OpenSearchTextSearch

            request = SearchRequest.model_validate(
                {
                    **request_payload({"op": "fuzzy", "field": "title", "value": "abcdef"}),
                    "authorization_scope": {"allowed_document_ids": list(range(1, 63))},
                    "pagination": {"page_size": 100},
                }
            )
            result = await OpenSearchTextSearch(store).search(request)
            assert result.pagination.total == len(result.results) == 62
        finally:
            await store.close()
            await cleanup(settings)

    asyncio.run(exercise())


def test_public_companions_preserve_large_lexical_puts_and_phrase_gaps(
    opensearch_test_connection: dict[str, Any],
    document_payload: dict[str, Any],
) -> None:
    from search_service.contracts import SearchRequest
    from search_service.infrastructure.opensearch.search import OpenSearchTextSearch

    settings = cluster_settings(opensearch_test_connection)

    async def exercise() -> None:
        store = OpenSearchStore(create_client(settings), settings)
        try:
            writer = DocumentWriter(store)
            await writer.index(
                1,
                IndexDocumentRequest.model_validate(
                    {
                        **document_payload,
                        "title": "large lexical input",
                        "content": "x" * 100_000 + " before " + "é" * 70 + " after",
                    }
                ),
            )
            await writer.index(
                2,
                IndexDocumentRequest.model_validate(
                    {
                        **document_payload,
                        "title": "control",
                        "content": "before after",
                    }
                ),
            )
            backend = OpenSearchTextSearch(store)
            for payload, expected in [
                ({"query": "x" * 255}, [1]),
                ({"query": "xxx", "mode": "simple"}, []),
                (request_payload({"op": "prefix", "field": "content", "value": "e"}), []),
                (
                    request_payload({"op": "phrase", "field": "content", "value": "before after"}),
                    [2],
                ),
            ]:
                result = await backend.search(
                    SearchRequest.model_validate(
                        {
                            **payload,
                            "authorization_scope": {"allowed_document_ids": [1, 2]},
                        }
                    )
                )
                assert [hit.document_id for hit in result.results] == expected
        finally:
            await store.close()
            await cleanup(settings)

    asyncio.run(exercise())
