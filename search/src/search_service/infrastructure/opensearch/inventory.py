"""Generation-bound, signed, expiring PIT cursors. No document text leaves this API."""

import base64
import hashlib
import hmac
import json
import secrets
from time import time
from typing import Any

from opensearchpy import TransportError

from search_service.application.projections import payload_checksum
from search_service.contracts import (
    IndexDocumentRequest,
    InventoryItem,
    InventoryRequest,
    InventoryResponse,
)
from search_service.errors import ApplicationError, IndexIncompatible, InvalidSearchQuery
from search_service.infrastructure.opensearch.store import OpenSearchStore, infrastructure_error


def checksum(source: dict[str, Any]) -> str | None:
    if source["deleted"]:
        return None
    # Legacy sources may lack the persisted operational checksum.
    return payload_checksum(
        source["document_id"],
        IndexDocumentRequest.model_validate(
            {k: source[k] for k in IndexDocumentRequest.model_fields if k in source}
        ),
    )


class Inventory:
    def __init__(self, store: OpenSearchStore) -> None:
        self.store = store
        configured = store.settings.inventory_cursor_secret
        credentials = store.settings.service_credentials
        self.secret = (
            configured.get_secret_value().encode()
            if configured
            else hashlib.sha256(
                "\n".join(
                    credentials[k].token.get_secret_value() for k in sorted(credentials)
                ).encode()
            ).digest()
            if credentials
            else secrets.token_bytes(32)
        )

    async def resolve(self, generation: str | None) -> tuple[str, str, dict[str, Any]]:
        store = self.store
        if generation is None:
            aliases = await store.client.indices.get_alias(name=store.alias)
            if len(aliases) != 1:
                raise IndexIncompatible()
            index = next(iter(aliases))
            metadata = (await store.client.indices.get(index=index))[index]
            return index, store._generation(metadata), metadata
        # Explicit UUID selection is limited to this deployment's physical-index namespace.
        all_indices = await store.client.indices.get(index=f"{store.settings.opensearch_index}*")
        for index, metadata in all_indices.items():
            if index != store.settings.opensearch_index and not index.startswith(
                store.settings.opensearch_index + "-rebuild-"
            ):
                continue
            if store._generation(metadata) == generation:
                return index, generation, metadata
        raise InvalidSearchQuery("Unknown index generation.")

    def encode(self, value: dict[str, Any]) -> str:
        payload = base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode())
        signature = hmac.digest(self.secret, payload, "sha256").hex().encode()
        return (payload + b"." + signature).decode()

    def decode(self, cursor: str) -> dict[str, Any]:
        try:
            payload, signature = cursor.encode("ascii").split(b".")
            if not hmac.compare_digest(
                hmac.digest(self.secret, payload, "sha256").hex().encode(), signature
            ):
                raise ValueError()
            value: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload))
            if value["expires"] <= time():
                raise ValueError()
            return value
        except ValueError, KeyError, TypeError, UnicodeError:
            raise InvalidSearchQuery("Invalid or expired inventory cursor.") from None

    async def __call__(self, request: InventoryRequest, service_id: str) -> InventoryResponse:
        store = self.store
        state: dict[str, Any]
        try:
            if request.cursor:
                state = self.decode(request.cursor)
                if (
                    state["page_size"] != request.page_size
                    or state["deleted"] != request.include_deleted
                    or state["selection"] != request.index_generation
                    or state["service"] != service_id
                ):
                    raise InvalidSearchQuery("Inventory cursor parameters cannot change.")
            else:
                index, generation, _ = await self.resolve(request.index_generation)
                pit = await store.client.create_pit(index=index, params={"keep_alive": "5m"})
                state = {
                    "pit": pit["pit_id"],
                    "generation": generation,
                    "selection": request.index_generation,
                    "page_size": request.page_size,
                    "deleted": request.include_deleted,
                    "service": service_id,
                    "expires": time() + store.settings.inventory_cursor_ttl_seconds,
                }
            body: dict[str, Any] = {
                "pit": {"id": state["pit"], "keep_alive": "5m"},
                "size": request.page_size + 1,
                "sort": [{"document_id": "asc"}],
                "query": {"match_all": {}}
                if request.include_deleted
                else {"term": {"deleted": False}},
                "track_total_hits": False,
            }
            if "after" in state:
                body["search_after"] = state["after"]
            response = await store.client.search(body=body)
            if response.get("timed_out") or response.get("_shards", {}).get("failed", 0):
                raise ApplicationError("INVENTORY_FAILED", "Inventory snapshot failed.", 503)
            hits = response["hits"]["hits"]
            page = hits[: request.page_size]
            items = [
                InventoryItem(
                    document_id=h["_source"]["document_id"],
                    source_version=h["_source"]["source_version"],
                    deleted=h["_source"]["deleted"],
                    payload_checksum=checksum(h["_source"]),
                )
                for h in page
            ]
            cursor = None
            if len(hits) > request.page_size:
                state["after"] = page[-1]["sort"]
                cursor = self.encode(state)
            else:
                await store.client.delete_pit(body={"pit_id": [state["pit"]]})
            return InventoryResponse(
                index_generation=state["generation"], items=items, next_cursor=cursor
            )
        except TransportError as exc:
            if request.cursor and exc.status_code in {400, 404}:
                raise InvalidSearchQuery("Invalid or expired inventory cursor.") from None
            raise infrastructure_error(exc) from None
