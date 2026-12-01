"""Explicit physical-index preparation, producer backfill, verification and atomic cutover.

No index is deleted. Activation drains source writes using OpenSearch's add-block API.
The retained previous index stays write-blocked, preventing stale writers after cutover.
Rollback uses the same reconciliation and verification path against the retained UUID.
"""

import hashlib
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from functools import wraps
from typing import Any
from uuid import uuid4

from opensearchpy import ConflictError, NotFoundError, RequestError, TransportError

from search_service.application.projections import document_projection, tombstone_projection
from search_service.contracts import (
    ActivateRebuildRequest,
    BackfillRevision,
    IndexDocumentRequest,
    PrepareRebuildRequest,
    RebuildLockResponse,
    RebuildResponse,
    RecoverRebuildRequest,
)
from search_service.errors import ApplicationError, IndexIncompatible, VersionConflict
from search_service.infrastructure.opensearch.inventory import Inventory, checksum
from search_service.infrastructure.opensearch.schema import (
    ACTIVE_FILTER,
    SCHEMA_VERSION,
    index_definition,
    validate_index,
)
from search_service.infrastructure.opensearch.store import OpenSearchStore, infrastructure_error


def rebuild_conflict() -> ApplicationError:
    return ApplicationError("REBUILD_CONFLICT", "Reconcile and verify the candidate again.", 409)


def serialized[**P, R](
    function: Callable[P, Coroutine[Any, Any, R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    @wraps(function)
    async def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
        manager = args[0]
        assert isinstance(manager, Rebuild)
        async with manager.lock():
            return await function(*args, **kwargs)

    return guarded


class Rebuild:
    def __init__(self, store: OpenSearchStore, inventory: Inventory) -> None:
        self.store, self.inventory = store, inventory
        self.control = store.settings.opensearch_index + "-control"

    @asynccontextmanager
    async def lock(self) -> AsyncIterator[None]:
        client = self.store.client
        acquired = None
        try:
            try:
                await client.indices.create(
                    index=self.control,
                    body={
                        "mappings": {
                            "dynamic": "strict",
                            "_meta": {"search_service_control": 1},
                            "properties": {
                                "operation_id": {"type": "keyword"},
                                "created_at": {"type": "date"},
                            },
                        }
                    },
                )
            except RequestError as exc:
                if exc.error != "resource_already_exists_exception":
                    raise
            metadata = (await client.indices.get(index=self.control))[self.control]
            if metadata.get("mappings", {}).get("_meta") != {"search_service_control": 1}:
                raise IndexIncompatible()
            try:
                acquired = await client.index(
                    index=self.control,
                    id="administration",
                    body={"operation_id": uuid4().hex, "created_at": datetime.now(UTC).isoformat()},
                    params={"op_type": "create", "refresh": "wait_for"},
                )
            except ConflictError:
                raise rebuild_conflict() from None
            yield
        except TransportError as exc:
            raise infrastructure_error(exc) from None
        finally:
            if acquired:
                await client.delete(
                    index=self.control,
                    id="administration",
                    params={
                        "if_seq_no": acquired["_seq_no"],
                        "if_primary_term": acquired["_primary_term"],
                        "refresh": "wait_for",
                    },
                )

    async def lock_status(self) -> RebuildLockResponse:
        generation = (await self.inventory.resolve(None))[1]
        try:
            current = await self.store.client.get(index=self.control, id="administration")
            return RebuildLockResponse(**current["_source"], active_generation=generation)
        except NotFoundError:
            return RebuildLockResponse(
                operation_id=None, created_at=None, active_generation=generation
            )
        except TransportError as exc:
            raise infrastructure_error(exc) from None

    async def recover(self, request: RecoverRebuildRequest) -> RebuildLockResponse:
        # Explicit crash recovery only. Caller must fence/stop the failed administrator
        # before invoking; token and generation CAS prevent releasing another lock.
        try:
            active, generation, _ = await self.inventory.resolve(None)
            current = await self.store.client.get(index=self.control, id="administration")
            if generation != request.expected_active_generation or (
                current["_source"]["operation_id"] != request.operation_id
            ):
                raise rebuild_conflict()
            await self.store.client.indices.put_settings(
                index=active, body={"index.blocks.write": False}
            )
            await self.store.client.delete(
                index=self.control,
                id="administration",
                params={
                    "if_seq_no": current["_seq_no"],
                    "if_primary_term": current["_primary_term"],
                    "refresh": "wait_for",
                },
            )
            return await self.lock_status()
        except TransportError as exc:
            raise infrastructure_error(exc) from None

    async def scan(self, index: str, *, ordered: bool = False) -> AsyncIterator[dict[str, Any]]:
        client = self.store.client
        response = await client.search(
            index=index,
            body={
                "query": {"match_all": {}},
                "size": 500,
                "sort": [{"document_id": "asc"}] if ordered else ["_doc"],
            },
            params={"scroll": "5m"},
        )
        scroll = response.get("_scroll_id")
        try:
            while True:
                if response.get("timed_out") or response["_shards"]["failed"]:
                    raise rebuild_conflict()
                hits = response["hits"]["hits"]
                if not hits:
                    break
                for hit in hits:
                    yield hit["_source"]
                response = await client.scroll(body={"scroll_id": scroll, "scroll": "5m"})
                scroll = response.get("_scroll_id", scroll)
        finally:
            if scroll:
                await client.clear_scroll(body={"scroll_id": [scroll]})

    @serialized
    async def prepare(self, request: PrepareRebuildRequest) -> RebuildResponse:
        try:
            source, generation, _ = await self.inventory.resolve(None)
            if generation != request.expected_active_generation:
                raise rebuild_conflict()
            target = self.store.settings.opensearch_index + "-rebuild-" + uuid4().hex
            definition = index_definition(
                self.store.alias, self.store.settings.public_search_language
            )
            definition.pop("aliases")
            definition["mappings"]["_meta"].update(
                source_generation=generation,
                require_public_metadata=request.require_public_metadata,
            )
            await self.store.client.indices.create(index=target, body=definition)
            metadata = (await self.store.client.indices.get(index=target))[target]
            target_generation = self.store._generation(metadata)
            # Seed from a consistent snapshot. Concurrent revisions are reconciled again
            # before activation; schema-1 metadata is explicitly backfilled by the producer.
            await self.synchronize(source, target, require_metadata=False)
            return RebuildResponse(
                index_generation=target_generation,
                source_generation=generation,
                schema_version=SCHEMA_VERSION,
                status="prepared",
            )
        except TransportError as exc:
            raise infrastructure_error(exc) from None

    async def candidate(self, generation: str) -> tuple[str, dict[str, Any]]:
        index, _, metadata = await self.inventory.resolve(generation)
        if not index.startswith(self.store.settings.opensearch_index + "-rebuild-"):
            # The original physical index can be a rollback target if its mapping is current.
            active, _, _ = await self.inventory.resolve(None)
            if index == active:
                raise rebuild_conflict()
        aliases = deepcopy(metadata)
        aliases["aliases"] = {self.store.alias: {"filter": ACTIVE_FILTER, "is_write_index": True}}
        validate_index(aliases, self.store.alias, self.store.settings.public_search_language)
        return index, metadata

    async def write(self, index: str, source: dict[str, Any]) -> None:
        client = self.store.client
        for _ in range(10):
            try:
                current = await client.get(index=index, id=str(source["document_id"]))
            except NotFoundError:
                current = None
            if current:
                old = current["_source"]
                if old["source_version"] > source["source_version"]:
                    return
                if old["source_version"] == source["source_version"]:
                    if old["deleted"] != source["deleted"] or checksum(old) != checksum(source):
                        raise VersionConflict()
                    return
            params = (
                {"if_seq_no": current["_seq_no"], "if_primary_term": current["_primary_term"]}
                if current
                else {"op_type": "create"}
            )
            try:
                response = await client.index(
                    index=index,
                    id=str(source["document_id"]),
                    body=await self.store.enrich(source),
                    params={**params, "refresh": "wait_for"},
                )
                if response.get("_shards", {}).get("failed") != 0:
                    raise rebuild_conflict()
                return
            except ConflictError:
                continue
        raise rebuild_conflict()

    @serialized
    async def backfill(self, generation: str, revision: BackfillRevision) -> None:
        try:
            index, _ = await self.candidate(generation)
            source = (
                document_projection(revision.document_id, revision.document)
                if revision.document
                else tombstone_projection(revision.document_id, revision.source_version)
            )
            # A same-version schema-1 seed may gain missing metadata; only a producer
            # explicitly invoking this operation can replace that incomplete seed.
            try:
                current = await self.store.client.get(index=index, id=str(revision.document_id))
            except NotFoundError:
                current = None
            if current and current["_source"]["source_version"] == revision.source_version:
                old = current["_source"]
                if old.get("public_metadata") is None and source.get("public_metadata") is not None:
                    # All original producer fields must remain identical at this revision.
                    for field in IndexDocumentRequest.model_fields.keys() - {"public_metadata"}:
                        if old.get(field) != source.get(field):
                            raise VersionConflict()
                    await self.store.client.index(
                        index=index,
                        id=str(revision.document_id),
                        body=await self.store.enrich(source),
                        params={
                            "refresh": "wait_for",
                            "if_seq_no": current["_seq_no"],
                            "if_primary_term": current["_primary_term"],
                        },
                    )
                    return
            await self.write(index, source)
        except TransportError as exc:
            raise infrastructure_error(exc) from None

    async def synchronize(self, source: str, target: str, *, require_metadata: bool) -> None:
        async for old in self.scan(source):
            if old["deleted"]:
                await self.write(
                    target, tombstone_projection(old["document_id"], old["source_version"])
                )
                continue
            try:
                candidate = (await self.store.client.get(index=target, id=str(old["document_id"])))[
                    "_source"
                ]
            except NotFoundError:
                candidate = None
            if candidate and candidate["source_version"] >= old["source_version"]:
                if candidate["source_version"] == old["source_version"]:
                    for field in IndexDocumentRequest.model_fields.keys() - {"public_metadata"}:
                        if candidate.get(field) != old.get(field):
                            raise rebuild_conflict()
                    if old.get("public_metadata") is not None and checksum(candidate) != checksum(
                        old
                    ):
                        raise rebuild_conflict()
                if (
                    require_metadata
                    and not candidate["deleted"]
                    and (candidate.get("public_metadata") is None)
                ):
                    raise rebuild_conflict()
                continue
            if require_metadata and old.get("public_metadata") is None:
                raise rebuild_conflict()
            document = IndexDocumentRequest.model_validate(
                {k: old[k] for k in IndexDocumentRequest.model_fields if k in old}
            )
            await self.write(target, document_projection(old["document_id"], document))

    async def manifest(self, target: str) -> tuple[str, int, int]:
        # Stream sorted logical digests; memory remains bounded by the scroll page.
        hasher = hashlib.sha256(b"[")
        first = True
        documents = tombstones = 0
        async for item in self.scan(target, ordered=True):
            digest = checksum(item)
            row = (item["document_id"], item["source_version"], item["deleted"], digest)
            if not first:
                hasher.update(b",")
            first = False
            hasher.update(json.dumps(row, separators=(",", ":")).encode())
            tombstones += int(item["deleted"])
            documents += int(not item["deleted"])
            if self.store.embeddings.ready and not item["deleted"]:
                from search_service.embeddings import MODEL_ID

                if item.get("embedding_model") != MODEL_ID or len(item.get("embedding", [])) != 384:
                    raise rebuild_conflict()
        hasher.update(b"]")
        return hasher.hexdigest(), documents, tombstones

    @serialized
    async def verify(self, generation: str) -> RebuildResponse:
        try:
            target, metadata = await self.candidate(generation)
            source, source_generation, _ = await self.inventory.resolve(None)
            # Retained rollback targets are unblocked explicitly, never removed.
            await self.store.client.indices.put_settings(
                index=target, body={"index.blocks.write": False}
            )
            require = metadata["mappings"]["_meta"].get("require_public_metadata", False)
            await self.synchronize(source, target, require_metadata=require)
            digest, documents, tombstones = await self.manifest(target)
            return RebuildResponse(
                index_generation=generation,
                source_generation=source_generation,
                schema_version=SCHEMA_VERSION,
                status="verified",
                manifest_checksum=digest,
                documents=documents,
                tombstones=tombstones,
            )
        except TransportError as exc:
            raise infrastructure_error(exc) from None

    @serialized
    async def activate(self, generation: str, request: ActivateRebuildRequest) -> RebuildResponse:
        source = target = ""
        activated = False
        source_blocked = target_blocked = False
        try:
            target, metadata = await self.candidate(generation)
            source, source_generation, _ = await self.inventory.resolve(None)
            if source_generation != request.expected_active_generation or source == target:
                raise rebuild_conflict()
            await self.store.client.indices.add_block(index=source, block="write")
            source_blocked = True
            # Alias must still refer to the expected source after draining in-flight writes.
            if (await self.inventory.resolve(None))[1] != source_generation:
                raise rebuild_conflict()
            require = metadata["mappings"]["_meta"].get("require_public_metadata", False)
            await self.synchronize(source, target, require_metadata=require)
            await self.store.client.indices.add_block(index=target, block="write")
            target_blocked = True
            digest, documents, tombstones = await self.manifest(target)
            if digest != request.manifest_checksum:
                raise rebuild_conflict()
            await self.store.client.indices.update_aliases(
                body={
                    "actions": [
                        {
                            "remove": {
                                "index": source,
                                "alias": self.store.alias,
                                "must_exist": True,
                            }
                        },
                        {
                            "add": {
                                "index": target,
                                "alias": self.store.alias,
                                "filter": ACTIVE_FILTER,
                                "is_write_index": True,
                            }
                        },
                    ]
                }
            )
            activated = True
            await self.store.client.indices.put_settings(
                index=target, body={"index.blocks.write": False}
            )
            return RebuildResponse(
                index_generation=generation,
                source_generation=source_generation,
                schema_version=SCHEMA_VERSION,
                status="active",
                manifest_checksum=digest,
                documents=documents,
                tombstones=tombstones,
            )
        except TransportError as exc:
            raise infrastructure_error(exc) from None
        finally:
            if source_blocked or target_blocked:
                active = (await self.inventory.resolve(None))[0]
                if active == target:
                    # Recover an alias change whose acknowledgement was lost.
                    await self.store.client.indices.put_settings(
                        index=target, body={"index.blocks.write": False}
                    )
            if not activated:
                # Never unblock a retained source after another administrator switched aliases.
                if source_blocked and (await self.inventory.resolve(None))[0] == source:
                    await self.store.client.indices.put_settings(
                        index=source, body={"index.blocks.write": False}
                    )
                if target_blocked and (await self.inventory.resolve(None))[0] != target:
                    await self.store.client.indices.put_settings(
                        index=target, body={"index.blocks.write": False}
                    )
