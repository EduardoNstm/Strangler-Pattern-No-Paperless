import asyncio
from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock

import pytest

from search_service.application.documents import DocumentWriter
from search_service.application.persistence import ConcurrentWrite, DocumentStore, StoredRevision
from search_service.application.projections import (
    document_projection,
    payload_checksum,
    tombstone_projection,
)
from search_service.contracts import IndexDocumentRequest
from search_service.errors import SearchUnavailable, VersionConflict


def test_projection_preserves_types_and_ocr(document_payload: dict[str, Any]) -> None:
    document = IndexDocumentRequest.model_validate(document_payload)
    source = document_projection(123, document)
    # Engine-only public companions are excluded from the existing logical contract/checksum.
    assert {
        key: value
        for key, value in source.items()
        if key not in {"public_search", "raw_search", "suggestions", "typed_custom_fields"}
    } == {
        **document_payload,
        "document_id": 123,
        "created_at": "2026-11-17T12:00:00.000000+00:00",
        "modified_at": "2026-11-17T12:05:00.000000+00:00",
        "deleted": False,
    }
    assert type(source["source_version"]) is int
    assert source["content"] == document.content
    assert source["tag_ids"] is not document.tag_ids


def test_null_fields_and_empty_ocr_are_complete(document_payload: dict[str, Any]) -> None:
    for field in ("correspondent_id", "document_type_id", "tag_ids", "owner_id"):
        document_payload[field] = [] if field == "tag_ids" else None
    document_payload["content"] = ""
    source = document_projection(123, IndexDocumentRequest.model_validate(document_payload))
    assert source["tag_ids"] == []
    assert source["content"] == ""
    assert source["correspondent_id"] is source["document_type_id"] is source["owner_id"] is None


def test_tombstone_retains_only_identity_and_revision() -> None:
    assert tombstone_projection(123, 16) == {
        "document_id": 123,
        "source_version": 16,
        "deleted": True,
    }


@pytest.mark.parametrize("exists", [False, True])
def test_index_creates_or_replaces_full_source(
    document_payload: dict[str, Any], exists: bool
) -> None:
    store = AsyncMock(spec=DocumentStore)
    store.put.return_value = "test-generation-0001"
    old = StoredRevision({"source_version": 14}, 5, 2) if exists else None
    store.get.return_value = old
    document = IndexDocumentRequest.model_validate(document_payload)
    response = asyncio.run(DocumentWriter(store).index(123, document))
    assert response.model_dump() == {
        "document_id": 123,
        "source_version": 15,
        "status": "completed",
        "payload_checksum": payload_checksum(123, document),
        "index_generation": "test-generation-0001",
    }
    store.put.assert_awaited_once_with(document_projection(123, document), expected=old)


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("incoming", [14, 15, 16])
def test_version_rules_include_recovery_after_tombstone(
    document_payload: dict[str, Any], deleted: bool, incoming: int
) -> None:
    store = AsyncMock(spec=DocumentStore)
    store.put.return_value = "test-generation-0001"
    document = IndexDocumentRequest.model_validate(document_payload)
    old_source = tombstone_projection(123, 15) if deleted else document_projection(123, document)
    old = StoredRevision(old_source, 2, 1)
    store.get.return_value = old
    document = document.model_copy(update={"source_version": incoming})
    writer = DocumentWriter(store)
    if incoming < 15 or (incoming == 15 and deleted):
        with pytest.raises(VersionConflict):
            asyncio.run(writer.index(123, document))
        store.put.assert_not_awaited()
    else:
        asyncio.run(writer.index(123, document))
        store.put.assert_awaited_once_with(document_projection(123, document), expected=old)


def test_same_revision_with_different_content_conflicts(document_payload: dict[str, Any]) -> None:
    document = IndexDocumentRequest.model_validate(document_payload)
    store = AsyncMock(spec=DocumentStore)
    store.get.return_value = StoredRevision(document_projection(123, document), 2, 1)
    with pytest.raises(VersionConflict):
        asyncio.run(
            DocumentWriter(store).index(123, document.model_copy(update={"content": "new"}))
        )
    store.put.assert_not_awaited()


def test_equivalent_timezone_is_an_idempotent_replay(document_payload: dict[str, Any]) -> None:
    document = IndexDocumentRequest.model_validate(document_payload)
    store = AsyncMock(spec=DocumentStore)
    store.put.return_value = "test-generation-0001"
    store.get.return_value = StoredRevision(document_projection(123, document), 2, 1)
    document_payload["created_at"] = "2026-11-17T09:00:00-03:00"
    asyncio.run(
        DocumentWriter(store).index(123, IndexDocumentRequest.model_validate(document_payload))
    )
    store.put.assert_awaited_once()


def test_reordered_duplicate_tags_are_an_idempotent_logical_replay(
    document_payload: dict[str, Any],
) -> None:
    document = IndexDocumentRequest.model_validate(document_payload)
    store = AsyncMock(spec=DocumentStore)
    store.put.return_value = "test-generation-0001"
    store.get.return_value = StoredRevision(document_projection(123, document), 2, 1)
    replay = document.model_copy(update={"tag_ids": [7, 4, 1, 7]})
    receipt = asyncio.run(DocumentWriter(store).index(123, replay))
    assert receipt.payload_checksum == payload_checksum(123, document)
    store.put.assert_awaited_once_with(
        document_projection(123, document), expected=store.get.return_value
    )


def test_existing_sources_with_legacy_tag_order_are_replayed(
    document_payload: dict[str, Any],
) -> None:
    document = IndexDocumentRequest.model_validate(document_payload)
    old = {**document_projection(123, document), "tag_ids": [7, 1, 4, 7]}
    store = AsyncMock(spec=DocumentStore)
    store.put.return_value = "test-generation-0001"
    store.get.return_value = StoredRevision(old, 2, 1)
    receipt = asyncio.run(DocumentWriter(store).index(123, document))
    assert receipt.payload_checksum == payload_checksum(123, document)
    store.put.assert_awaited_once_with(
        document_projection(123, document), expected=store.get.return_value
    )


@pytest.mark.parametrize("state", ["absent", "active", "deleted"])
def test_delete_creates_or_replaces_minimal_tombstone(state: str) -> None:
    store = AsyncMock(spec=DocumentStore)
    current = {
        "absent": None,
        "active": StoredRevision({"source_version": 15, "content": "private"}, 1, 1),
        "deleted": StoredRevision(tombstone_projection(123, 16), 2, 1),
    }[state]
    store.get.return_value = current
    asyncio.run(DocumentWriter(store).delete(123, 16))
    store.put.assert_awaited_once_with(tombstone_projection(123, 16), expected=current)


@pytest.mark.parametrize("version", [15, 16])
def test_delete_cannot_replace_newer_or_same_version_active_source(version: int) -> None:
    store = AsyncMock(spec=DocumentStore)
    store.get.return_value = StoredRevision({"source_version": version, "deleted": False}, 1, 1)
    with pytest.raises(VersionConflict):
        asyncio.run(DocumentWriter(store).delete(123, 15))
    store.put.assert_not_awaited()


def test_cas_race_reloads_and_rejects_old_revision(document_payload: dict[str, Any]) -> None:
    store = AsyncMock(spec=DocumentStore)
    store.get.side_effect = [None, StoredRevision({"source_version": 16}, 1, 1)]
    store.put.side_effect = ConcurrentWrite()
    with pytest.raises(VersionConflict):
        asyncio.run(
            DocumentWriter(store).index(123, IndexDocumentRequest.model_validate(document_payload))
        )
    assert store.get.await_count == 2
    assert store.put.await_count == 1


def test_cas_retries_are_bounded() -> None:
    store = AsyncMock(spec=DocumentStore)
    store.get.return_value = None
    store.put.side_effect = ConcurrentWrite()
    with pytest.raises(VersionConflict):
        asyncio.run(DocumentWriter(store, conflict_retries=2).delete(123, 16))
    assert store.put.await_count == 3


def test_failed_write_never_returns_success(document_payload: dict[str, Any]) -> None:
    store = AsyncMock(spec=DocumentStore)
    store.get.return_value = None
    store.put.side_effect = SearchUnavailable()
    with pytest.raises(SearchUnavailable):
        asyncio.run(
            DocumentWriter(store).index(123, IndexDocumentRequest.model_validate(document_payload))
        )


def test_concurrent_application_writers_use_atomic_expected_revisions(
    document_payload: dict[str, Any],
) -> None:
    async def exercise() -> None:
        # This mock models backend CAS, with a barrier forcing both callers to read absence.
        store = AsyncMock(spec=DocumentStore)
        state: StoredRevision | None = None
        reads = 0
        both_read = asyncio.Event()

        async def get(document_id: int) -> StoredRevision | None:
            nonlocal reads
            snapshot = state
            reads += 1
            if reads <= 2:
                if reads == 2:
                    both_read.set()
                await both_read.wait()
            return deepcopy(snapshot)

        async def put(source: dict[str, Any], *, expected: StoredRevision | None) -> str:
            nonlocal state
            if expected != state:
                raise ConcurrentWrite()
            state = StoredRevision(deepcopy(source), (state.sequence_number + 1) if state else 0, 1)
            return "test-generation-0001"

        store.get.side_effect = get
        store.put.side_effect = put
        document = IndexDocumentRequest.model_validate(document_payload)
        # Independent use cases represent separate processes; no application lock is involved.
        results = await asyncio.gather(
            DocumentWriter(store).index(123, document),
            DocumentWriter(store).index(123, document.model_copy(update={"source_version": 16})),
            return_exceptions=True,
        )
        assert all(
            not isinstance(result, Exception) or isinstance(result, VersionConflict)
            for result in results
        )
        assert state is not None
        assert state.source["source_version"] == 16

    asyncio.run(exercise())
