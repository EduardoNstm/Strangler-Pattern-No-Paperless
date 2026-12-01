"""Opt-in tests against a disposable cluster; never consume production credentials."""

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from opensearchpy import ConnectionTimeout
from pydantic import AnyHttpUrl

from search_service.app import create_app
from search_service.application.documents import DocumentWriter
from search_service.application.projections import (
    document_projection,
    payload_checksum,
    tombstone_projection,
)
from search_service.config import Settings
from search_service.contracts import IndexDocumentRequest
from search_service.errors import IndexIncompatible, SearchUnavailable, VersionConflict
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.store import OpenSearchStore

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("OPENSEARCH_TEST_URL"), reason="OPENSEARCH_TEST_URL is not configured"
    ),
]


@pytest.fixture
def cluster_settings(
    monkeypatch: pytest.MonkeyPatch, opensearch_test_connection: dict[str, Any]
) -> Iterator[Settings]:
    monkeypatch.setattr("search_service.app.create_client", create_client)
    settings = Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index=f"test-search03-{uuid4().hex}",
        opensearch_timeout_seconds=5,
        opensearch_max_retries=0,
        opensearch_conflict_retries=10,
        **opensearch_test_connection,
    )
    yield settings

    async def cleanup() -> None:
        assert settings.opensearch_index.startswith("test-search03-")
        client = create_client(settings)
        try:
            await client.indices.delete(index=settings.opensearch_index, params={"ignore": 404})
        finally:
            await client.close()

    asyncio.run(cleanup())


def test_real_upsert_delete_and_full_replacement(
    cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        writer = DocumentWriter(store)
        document = IndexDocumentRequest.model_validate(document_payload)
        try:
            await store.initialize()
            assert await store.is_ready()
            receipt = await writer.index(123, document)
            assert receipt.status == "completed"
            assert receipt.source_version == document.source_version
            assert receipt.payload_checksum == payload_checksum(123, document)
            metadata = await store.client.indices.get(index=store.index)
            assert receipt.index_generation == metadata[store.index]["settings"]["index"]["uuid"]
            # Immediately searchable on the first successful receipt, without polling/refresh.
            assert (await store.client.count(index=store.alias))["count"] == 1
            assert await writer.index(123, document) == receipt
            stored = await store.get(123)
            assert stored is not None
            assert logical_source(stored.source) == document_projection(123, document)
            assert (await store.client.count(index=store.alias))["count"] == 1
            # Complete replacement explicitly clears nullable metadata and tags.
            update = {
                "title": "Novo título",
                "content": "OCR atualizado: çã 漢字\n\t",
                "created_at": "2025-01-01T09:00:00.123456-03:00",
                "modified_at": "2026-11-17T13:00:00Z",
                "source_version": 16,
                "correspondent_id": None,
                "document_type_id": None,
                "tag_ids": [],
                "owner_id": None,
            }
            newer = IndexDocumentRequest.model_validate(update)
            await writer.index(123, newer)
            stored = await store.get(123)
            assert stored is not None and logical_source(stored.source) == document_projection(
                123, newer
            )
            with pytest.raises(VersionConflict):
                await writer.index(123, document)
            with pytest.raises(VersionConflict):
                await writer.index(123, newer.model_copy(update={"title": "conflito"}))
            await writer.delete(123, 17)
            await writer.delete(123, 17)
            stored = await store.get(123)
            assert stored is not None and logical_source(stored.source) == tombstone_projection(
                123, 17
            )
            assert (await store.client.count(index=store.alias))["count"] == 0
            with pytest.raises(VersionConflict):
                await writer.index(123, newer)
            await writer.index(123, newer.model_copy(update={"source_version": 18}))
            assert (await store.client.count(index=store.alias))["count"] == 1
            await writer.delete(999, 5)
            await writer.delete(999, 5)
            with pytest.raises(VersionConflict):
                await writer.index(999, document.model_copy(update={"source_version": 4}))
        finally:
            await store.close()

    asyncio.run(exercise())


def test_real_concurrent_writers_and_deletion_races(
    cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    async def exercise() -> None:
        stores = [
            OpenSearchStore(create_client(cluster_settings), cluster_settings) for _ in range(2)
        ]
        writers = [DocumentWriter(store, conflict_retries=10) for store in stores]
        document = IndexDocumentRequest.model_validate(document_payload)
        try:
            # Two service instances may race on index creation as well as document writes.
            await asyncio.gather(*(store.initialize() for store in stores))
            results = await asyncio.gather(
                writers[0].index(123, document),
                writers[1].index(123, document.model_copy(update={"source_version": 16})),
                return_exceptions=True,
            )
            assert all(
                not isinstance(result, Exception) or isinstance(result, VersionConflict)
                for result in results
            )
            stored = await stores[0].get(123)
            assert stored is not None and stored.source["source_version"] == 16
            deletion_results = await asyncio.gather(
                writers[0].delete(123, 18),
                writers[1].index(123, document.model_copy(update={"source_version": 17})),
                return_exceptions=True,
            )
            assert all(
                not isinstance(result, Exception) or isinstance(result, VersionConflict)
                for result in deletion_results
            )
            stored = await stores[0].get(123)
            assert stored is not None and logical_source(stored.source) == tombstone_projection(
                123, 18
            )
            # Same version, conflicting source: exactly one wins across two clients.
            results = await asyncio.gather(
                writers[0].index(124, document),
                writers[1].index(124, document.model_copy(update={"content": "different"})),
                return_exceptions=True,
            )
            assert sum(isinstance(result, VersionConflict) for result in results) == 1
            assert sum(not isinstance(result, Exception) for result in results) == 1
        finally:
            await asyncio.gather(*(store.close() for store in stores))

    asyncio.run(exercise())


def test_real_replay_after_lost_acknowledgment(
    cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        writer = DocumentWriter(store)
        document = IndexDocumentRequest.model_validate(document_payload)
        original_index = store.client.index

        async def lose_acknowledgment(**kwargs: Any) -> None:
            await original_index(**kwargs)
            raise ConnectionTimeout("TIMEOUT", "simulated lost acknowledgment", None)

        try:
            with patch.object(store.client, "index", side_effect=lose_acknowledgment):
                with pytest.raises(SearchUnavailable):
                    await writer.index(123, document)
            await writer.index(123, document)
            stored = await store.get(123)
            assert stored is not None and logical_source(stored.source) == document_projection(
                123, document
            )
            assert (await store.client.count(index=store.alias))["count"] == 1
        finally:
            await store.close()

    asyncio.run(exercise())


def test_real_http_lifecycle_and_readiness(
    cluster_settings: Settings, document_payload: dict[str, Any], auth_headers: dict[str, str]
) -> None:
    with TestClient(create_app(cluster_settings), headers=auth_headers) as client:
        assert client.get("/health/ready").status_code == 200
        assert (
            client.put("/internal/v1/index/documents/123", json=document_payload).status_code == 200
        )
    # Recreating the application reuses existing persistent data and validates the schema.
    with TestClient(create_app(cluster_settings), headers=auth_headers) as client:
        assert (
            client.put("/internal/v1/index/documents/123", json=document_payload).status_code == 200
        )
        assert (
            client.delete("/internal/v1/index/documents/123?source_version=16").status_code == 204
        )
        assert (
            client.put("/internal/v1/index/documents/123", json=document_payload).status_code == 409
        )
        assert client.get("/health/live").status_code == 200


def test_real_readiness_detects_write_block_and_incompatible_schema(
    cluster_settings: Settings,
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        try:
            await store.initialize()
            await store.client.indices.put_settings(
                index=store.index, body={"index.blocks.write": True}
            )
            assert not await store.is_ready()
            await store.client.indices.put_settings(
                index=store.index, body={"index.blocks.write": False}
            )
            assert await store.is_ready()
            await store.client.indices.put_mapping(
                index=store.index, body={"_meta": {"search_service_schema": 999}}
            )
            assert not await store.is_ready()
            other = OpenSearchStore(store.client, cluster_settings)
            with pytest.raises(IndexIncompatible):
                await other.initialize()
            assert await store.client.indices.exists(index=store.index)
        finally:
            await store.close()

    asyncio.run(exercise())


def test_real_flushed_documents_and_tombstones_survive_client_recreation(
    cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    async def exercise() -> None:
        first = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        document = IndexDocumentRequest.model_validate(document_payload)
        try:
            writer = DocumentWriter(first)
            await writer.index(123, document)
            await writer.delete(124, 16)
            await first.client.indices.flush(index=first.index)
        finally:
            await first.close()
        recovered = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        try:
            await recovered.initialize()
            stored = await recovered.get(123)
            tombstone = await recovered.get(124)
            assert stored is not None and logical_source(stored.source) == document_projection(
                123, document
            )
            assert tombstone is not None and logical_source(
                tombstone.source
            ) == tombstone_projection(124, 16)
            with pytest.raises(VersionConflict):
                await DocumentWriter(recovered).index(124, document)
        finally:
            await recovered.close()

    asyncio.run(exercise())


@pytest.mark.engine_restart
@pytest.mark.skipif(
    not os.environ.get("OPENSEARCH_TEST_CONTAINER"),
    reason="OPENSEARCH_TEST_CONTAINER is required to restart the disposable engine",
)
def test_real_documents_and_tombstones_persist_after_engine_restart(
    cluster_settings: Settings, document_payload: dict[str, Any]
) -> None:
    if os.environ.get("EMBEDDING_TEST_MODEL_PATH"):
        cluster_settings = cluster_settings.model_copy(
            update={"embedding_model_path": Path(os.environ["EMBEDDING_TEST_MODEL_PATH"])}
        )
    container = os.environ["OPENSEARCH_TEST_CONTAINER"]
    if not container.startswith("search03-opensearch-"):
        pytest.fail("Refusing to restart a container outside the SEARCH-03 test namespace.")
    owner = os.environ.get("OPENSEARCH_TEST_OWNER")
    inspected = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            '{{index .Config.Labels "search.test.owner"}}',
            container,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    if not owner or inspected != owner:
        pytest.fail("Refusing to restart a disposable container without matching ownership.")

    async def write() -> None:
        store = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        try:
            if cluster_settings.embedding_model_path is not None:
                await asyncio.to_thread(store.embeddings.load)
            writer = DocumentWriter(store)
            await writer.index(123, IndexDocumentRequest.model_validate(document_payload))
            await writer.delete(124, 16)
        finally:
            await store.close()

    asyncio.run(write())
    subprocess.run(["docker", "restart", "--time", "10", container], check=True, timeout=60)

    async def recover() -> None:
        store = OpenSearchStore(create_client(cluster_settings), cluster_settings)
        try:
            async with asyncio.timeout(60):
                for _ in range(120):
                    if await store.is_ready():
                        break
                    await asyncio.sleep(0.5)
                else:
                    raise AssertionError("OpenSearch did not recover after restart.")
            await store.initialize()
            document = await store.get(123)
            tombstone = await store.get(124)
            assert document is not None
            if cluster_settings.embedding_model_path is not None:
                from search_service.embeddings import MODEL_ID

                assert document.source["embedding_model"] == MODEL_ID
                assert len(document.source["embedding"]) == 384
                response = await store.client.search(
                    index=store.index,
                    body={
                        "query": {
                            "script_score": {
                                "query": {"terms": {"document_id": [123]}},
                                "script": {
                                    "lang": "knn",
                                    "source": "knn_score",
                                    "params": {
                                        "field": "embedding",
                                        "space_type": "cosinesimil",
                                        "query_value": document.source["embedding"],
                                    },
                                },
                            }
                        },
                        "_source": ["document_id"],
                    },
                )
                assert response["hits"]["hits"][0]["_source"]["document_id"] == 123
            assert logical_source(document.source) == document_projection(
                123, IndexDocumentRequest.model_validate(document_payload)
            )
            assert tombstone is not None and logical_source(
                tombstone.source
            ) == tombstone_projection(124, 16)
            with pytest.raises(VersionConflict):
                await DocumentWriter(store).index(
                    124, IndexDocumentRequest.model_validate(document_payload)
                )
        finally:
            await store.close()

    asyncio.run(recover())


def logical_source(source: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in source.items()
        if k not in {"payload_checksum", "indexed_at", "embedding", "embedding_model"}
    }
