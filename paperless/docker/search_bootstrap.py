"""Initialize with SEARCH's own implementation before exposing readiness.

The service image owns schema validation and idempotency. Known old schemas can
be upgraded through a verified alias transition; physical indices are retained.
"""

# ruff: noqa: INP001, T201
import asyncio
import json
import logging
import os

from search_service.config import Settings
from search_service.errors import IndexIncompatible
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.store import OpenSearchStore


async def initialize():
    settings = Settings()
    logging.disable(logging.CRITICAL)
    for attempt in range(4):
        client = create_client(settings)
        try:
            async with asyncio.timeout(20):
                await OpenSearchStore(client, settings).initialize()
            print(
                json.dumps({"operation": "search.bootstrap", "status": "success"}),
                flush=True,
            )
            return
        except IndexIncompatible:
            if os.environ.get("SEARCH_MIGRATE_SCHEMA", "false").lower() == "true":
                from search_service.migrate import migrate

                try:
                    async with asyncio.timeout(600):
                        result = await migrate(settings)
                except Exception:
                    print(
                        json.dumps(
                            {
                                "operation": "search.bootstrap.migrate",
                                "status": "failure",
                                "error_code": "SCHEMA_MIGRATION_FAILED",
                            },
                        ),
                        flush=True,
                    )
                    raise SystemExit(2) from None
                print(
                    json.dumps({"operation": "search.bootstrap.migrate", **result}),
                    flush=True,
                )
                return
            print(
                json.dumps(
                    {
                        "operation": "search.bootstrap",
                        "status": "failure",
                        "error_code": "INDEX_INCOMPATIBLE",
                    },
                ),
                flush=True,
            )
            raise SystemExit(2) from None
        except Exception:
            if attempt == 3:
                print(
                    json.dumps(
                        {
                            "operation": "search.bootstrap",
                            "status": "failure",
                            "error_code": "INITIALIZATION_UNAVAILABLE",
                        },
                    ),
                    flush=True,
                )
                raise SystemExit(1) from None
        finally:
            await client.close()
        await asyncio.sleep(2**attempt)


if __name__ == "__main__":
    asyncio.run(initialize())
    os.execvp("search-service", ["search-service"])
