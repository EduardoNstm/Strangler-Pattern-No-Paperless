import asyncio
import re
from datetime import UTC, datetime
from math import ceil
from typing import Any

from opensearchpy import AsyncOpenSearch, ConflictError, NotFoundError, RequestError, TransportError

from search_service.application.persistence import ConcurrentWrite, StoredRevision
from search_service.application.projections import payload_checksum
from search_service.config import Settings
from search_service.contracts import IndexDocumentRequest
from search_service.embeddings import MODEL_ID, Embeddings
from search_service.errors import (
    ApplicationError,
    IndexIncompatible,
    IndexMissing,
    IndexWriteFailed,
    SearchUnavailable,
)
from search_service.infrastructure.opensearch.schema import index_definition, validate_index


def infrastructure_error(error: TransportError) -> ApplicationError:
    if error.error == "index_not_found_exception":
        return IndexMissing()
    if error.status_code == 400:
        return IndexWriteFailed()
    return SearchUnavailable()


class OpenSearchStore:
    def __init__(self, client: AsyncOpenSearch, settings: Settings) -> None:
        self.client = client
        self.settings = settings
        self.index = settings.opensearch_index
        self.alias = f"{self.index}-active"
        self.initialized = False
        self.generation: str | None = None
        self._initialization_lock = asyncio.Lock()
        self.embeddings = Embeddings(settings.embedding_model_path)

    async def initialize(self) -> None:
        async with self._initialization_lock:
            if self.initialized:
                return
            try:
                try:
                    aliases = await self.client.indices.get_alias(name=self.alias)
                    if len(aliases) != 1:
                        raise IndexIncompatible()
                    self.index = next(iter(aliases))
                except NotFoundError:
                    pass
                try:
                    metadata = await self.client.indices.get(index=self.index)
                except NotFoundError:
                    try:
                        response = await self.client.indices.create(
                            index=self.index,
                            body=index_definition(self.alias, self.settings.public_search_language),
                        )
                        if response.get("acknowledged") is not True:
                            raise SearchUnavailable()
                    except RequestError as exc:
                        if exc.error != "resource_already_exists_exception":
                            raise
                    metadata = await self.client.indices.get(index=self.index)
                validate_index(
                    metadata[self.index], self.alias, self.settings.public_search_language
                )
                await self._validate_alias()
                self.generation = self._generation(metadata[self.index])
                self.initialized = True
            except TransportError as exc:
                raise infrastructure_error(exc) from None

    async def _validate_alias(self) -> None:
        aliases = await self.client.indices.get_alias(name=self.alias)
        if set(aliases) != {self.index}:
            raise IndexIncompatible()

    @staticmethod
    def _generation(metadata: dict[str, Any]) -> str:
        generation = metadata.get("settings", {}).get("index", {}).get("uuid")
        if (
            not isinstance(generation, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", generation) is None
        ):
            raise IndexIncompatible()
        return generation

    async def get_generation(self) -> str:
        """Read current metadata; never create an index from a capabilities request.

        Follow a verified alias cutover to a new physical name. Reject physical-name reuse;
        CAS tokens also retain the physical index that supplied their sequence number.
        """
        try:
            aliases = await self.client.indices.get_alias(name=self.alias)
            if len(aliases) != 1:
                raise IndexIncompatible()
            physical = next(iter(aliases))
            if physical != self.index:
                metadata = await self.client.indices.get(index=physical)
                validate_index(metadata[physical], self.alias, self.settings.public_search_language)
                self.index = physical
                self.generation = self._generation(metadata[physical])
            metadata = await self.client.indices.get(index=self.index)
            validate_index(metadata[self.index], self.alias, self.settings.public_search_language)
            await self._validate_alias()
            generation = self._generation(metadata[self.index])
        except TransportError as exc:
            raise infrastructure_error(exc) from None
        if self.generation is not None and generation != self.generation:
            raise IndexIncompatible()
        return generation

    async def close(self) -> None:
        self.initialized = False
        await self.client.close()

    async def is_ready(self) -> bool:
        # Read-only metadata checks. Never create indexes or perform a write here.
        try:
            async with asyncio.timeout(self.settings.readiness_timeout_seconds):
                await self.get_generation()
                metadata = await self.client.indices.get(index=self.index)
                validate_index(
                    metadata[self.index], self.alias, self.settings.public_search_language
                )
                await self._validate_alias()
                generation = self._generation(metadata[self.index])
                if self.generation is not None and generation != self.generation:
                    return False
                index_settings = metadata[self.index]["settings"]["index"]
                if any(
                    str(value).lower() == "true"
                    for value in index_settings.get("blocks", {}).values()
                ):
                    return False
                blocks = await self.client.cluster.state(metric="blocks", index=self.index)
                if blocks.get("blocks", {}).get("global"):
                    return False
                health = await self.client.cluster.health(index=self.index)
                return health.get("status") in {"green", "yellow"} and not health.get("timed_out")
        except ApplicationError, TransportError, TimeoutError:
            return False

    async def get(self, document_id: int) -> StoredRevision | None:
        await self.initialize()
        await self.get_generation()
        physical = self.index
        try:
            response = await self.client.get(index=physical, id=str(document_id))
        except NotFoundError as exc:
            if exc.error == "index_not_found_exception":
                raise IndexMissing() from None
            if isinstance(exc.info, dict) and exc.info.get("found") is False:
                return None
            raise SearchUnavailable() from None
        except TransportError as exc:
            raise infrastructure_error(exc) from None
        return StoredRevision(
            source=response["_source"],
            sequence_number=response["_seq_no"],
            primary_term=response["_primary_term"],
            index=physical,
        )

    async def put(self, source: dict[str, Any], *, expected: StoredRevision | None) -> str:
        await self.initialize()
        generation = await self.get_generation()
        physical = self.index
        if expected is not None and expected.index is not None and expected.index != physical:
            raise ConcurrentWrite()
        source = await self.enrich(source, expected)
        params: dict[str, Any] = {
            "refresh": "wait_for",
            "timeout": f"{ceil(self.settings.opensearch_timeout_seconds * 1000)}ms",
            # Without this explicit numeric value opensearch-py treats `timeout` as
            # the HTTP timeout instead of forwarding the OpenSearch duration string.
            "request_timeout": self.settings.opensearch_timeout_seconds,
        }
        if expected is None:
            params["op_type"] = "create"
        else:
            params.update(if_seq_no=expected.sequence_number, if_primary_term=expected.primary_term)
        try:
            response = await self.client.index(
                index=physical, id=str(source["document_id"]), body=source, params=params
            )
        except ConflictError:
            raise ConcurrentWrite() from None
        except TransportError as exc:
            raise infrastructure_error(exc) from None
        shards = response.get("_shards")
        if (
            response.get("result") not in {"created", "updated"}
            or response.get("_index") != self.index
            or response.get("_id") != str(source["document_id"])
            or not isinstance(shards, dict)
            or type(shards.get("failed")) is not int
            or shards["failed"] != 0
            or type(shards.get("successful")) is not int
            or shards["successful"] < 1
        ):
            raise IndexWriteFailed()
        # Reject an acknowledgement from a replacement/moved index, even if the configured
        # name was reused. wait_for above confirms refresh; request durability was validated.
        if await self.get_generation() != generation:
            raise IndexIncompatible()
        return generation

    async def enrich(
        self, source: dict[str, Any], expected: StoredRevision | None = None
    ) -> dict[str, Any]:
        source = dict(source)
        if expected is not None and expected.source["source_version"] == source["source_version"]:
            # Exact replay retains actual indexing time and the existing deterministic vector.
            for key in ("indexed_at", "payload_checksum", "embedding", "embedding_model"):
                if key in expected.source:
                    source[key] = expected.source[key]
        source.setdefault("indexed_at", datetime.now(UTC).isoformat(timespec="microseconds"))
        if not source["deleted"]:
            logical = {k: source[k] for k in IndexDocumentRequest.model_fields if k in source}
            source["payload_checksum"] = payload_checksum(
                source["document_id"], IndexDocumentRequest.model_validate(logical)
            )
            if self.embeddings.ready and source.get("embedding_model") != MODEL_ID:
                source["embedding"] = await self.embeddings.encode(
                    source["title"] + "\n" + source["content"]
                )
                source["embedding_model"] = MODEL_ID
        return source
