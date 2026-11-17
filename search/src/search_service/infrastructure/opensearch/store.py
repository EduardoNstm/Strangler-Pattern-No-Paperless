import asyncio
from math import ceil
from typing import Any

from opensearchpy import AsyncOpenSearch, ConflictError, NotFoundError, RequestError, TransportError

from search_service.application.persistence import ConcurrentWrite, StoredRevision
from search_service.config import Settings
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
        self._initialization_lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self._initialization_lock:
            if self.initialized:
                return
            try:
                try:
                    metadata = await self.client.indices.get(index=self.index)
                except NotFoundError:
                    try:
                        response = await self.client.indices.create(
                            index=self.index, body=index_definition(self.alias)
                        )
                        if response.get("acknowledged") is not True:
                            raise SearchUnavailable()
                    except RequestError as exc:
                        if exc.error != "resource_already_exists_exception":
                            raise
                    metadata = await self.client.indices.get(index=self.index)
                validate_index(metadata[self.index], self.alias)
                await self._validate_alias()
                self.initialized = True
            except TransportError as exc:
                raise infrastructure_error(exc) from None

    async def _validate_alias(self) -> None:
        aliases = await self.client.indices.get_alias(name=self.alias)
        if set(aliases) != {self.index}:
            raise IndexIncompatible()

    async def close(self) -> None:
        self.initialized = False
        await self.client.close()

    async def is_ready(self) -> bool:
        # Read-only metadata checks. Never create indexes or perform a write here.
        try:
            async with asyncio.timeout(self.settings.readiness_timeout_seconds):
                metadata = await self.client.indices.get(index=self.index)
                validate_index(metadata[self.index], self.alias)
                await self._validate_alias()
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
        try:
            response = await self.client.get(index=self.alias, id=str(document_id))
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
        )

    async def put(self, source: dict[str, Any], *, expected: StoredRevision | None) -> None:
        await self.initialize()
        params: dict[str, Any] = {
            "refresh": "wait_for",
            "require_alias": "true",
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
                index=self.alias, id=str(source["document_id"]), body=source, params=params
            )
        except ConflictError:
            raise ConcurrentWrite() from None
        except TransportError as exc:
            raise infrastructure_error(exc) from None
        if (
            response.get("result") not in {"created", "updated"}
            or response.get("_shards", {}).get("failed", 0) != 0
            or response.get("_shards", {}).get("successful", 0) < 1
        ):
            raise IndexWriteFailed()
