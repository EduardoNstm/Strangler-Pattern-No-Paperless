"""Non-destructive upgrade of known physical schemas through verified alias CAS."""

import argparse
import asyncio
import json

from opensearchpy import NotFoundError

from search_service.config import Settings
from search_service.contracts import ActivateRebuildRequest, PrepareRebuildRequest
from search_service.errors import IndexIncompatible
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.inventory import Inventory
from search_service.infrastructure.opensearch.rebuild import Rebuild
from search_service.infrastructure.opensearch.schema import SCHEMA_VERSION, validate_index
from search_service.infrastructure.opensearch.store import OpenSearchStore


async def migrate(settings: Settings, *, dry_run: bool = False) -> dict[str, object]:
    client = create_client(settings)
    store = OpenSearchStore(client, settings)
    try:
        inventory = Inventory(store)
        try:
            _, generation, metadata = await inventory.resolve(None)
        except NotFoundError:
            if not dry_run:
                await store.initialize()
            return {"status": "empty", "schema_version": SCHEMA_VERSION}
        try:
            validate_index(metadata, store.alias, settings.public_search_language)
        except IndexIncompatible:
            previous = metadata.get("mappings", {}).get("_meta", {}).get("search_service_schema")
            if type(previous) is not int or previous not in {1, 2, SCHEMA_VERSION}:
                raise IndexIncompatible() from None
        else:
            return {"status": "current", "index_generation": generation}
        if dry_run:
            return {
                "status": "upgrade_required",
                "index_generation": generation,
                "schema_version": SCHEMA_VERSION,
            }
        await asyncio.to_thread(store.embeddings.load)
        manager = Rebuild(store, inventory)
        candidate = await manager.prepare(
            PrepareRebuildRequest(
                expected_active_generation=generation, require_public_metadata=False
            )
        )
        verified = await manager.verify(candidate.index_generation)
        assert verified.manifest_checksum is not None
        activated = await manager.activate(
            candidate.index_generation,
            ActivateRebuildRequest(
                expected_active_generation=generation,
                manifest_checksum=verified.manifest_checksum,
            ),
        )
        return {
            "status": "upgraded",
            "source_generation": generation,
            "index_generation": activated.index_generation,
        }
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        result = asyncio.run(migrate(Settings(), dry_run=args.dry_run))
    except Exception:
        print(json.dumps({"status": "failed", "error_code": "MIGRATION_FAILED"}))
        raise SystemExit(1) from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
