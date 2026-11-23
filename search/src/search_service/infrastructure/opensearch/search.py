"""Execute scoped searches using the existing store's client, alias and lifecycle."""

import asyncio
from contextlib import nullcontext

from opensearchpy import TransportError

from search_service.application.search import validate_result_window
from search_service.contracts import SearchRequest, SearchResponse
from search_service.errors import IndexMissing, InvalidSearchQuery, SearchUnavailable
from search_service.infrastructure.opensearch.highlights import HighlightOptions
from search_service.infrastructure.opensearch.public_query import prepare_public_query
from search_service.infrastructure.opensearch.query import build_text_query
from search_service.infrastructure.opensearch.results import convert_search_response
from search_service.infrastructure.opensearch.store import OpenSearchStore
from search_service.infrastructure.opensearch.vector import VectorSearch
from search_service.telemetry import current_telemetry


class OpenSearchTextSearch:
    def __init__(self, store: OpenSearchStore) -> None:
        self.store = store

    async def get_generation(self) -> str:
        return await self.store.get_generation()

    async def search(self, request: SearchRequest) -> SearchResponse:
        validate_result_window(request.pagination)
        timeout = self.store.settings.opensearch_timeout_seconds
        options = HighlightOptions(
            fragment_size=self.store.settings.snippet_fragment_size,
            max_fragments=self.store.settings.snippet_max_fragments,
        )
        try:
            await self.store.initialize()
            generation = await self.store.get_generation()
            physical = self.store.index
            public_query = (
                await prepare_public_query(
                    request, self.store.client, self.store.settings.public_search_language
                )
                if request.mode != "lexical"
                else None
            )
            body = build_text_query(
                request,
                timeout_seconds=timeout,
                highlight_options=options,
                public_query=public_query,
            )
            await self.store.initialize()
            if request.include_metadata:
                body["_source"].extend(["source_version", "indexed_at"])
            if request.strategy != "lexical":
                telemetry = current_telemetry.get()
                with (
                    telemetry.operation("search.vector." + request.strategy)
                    if telemetry
                    else nullcontext()
                ):
                    async with asyncio.timeout(timeout):
                        result = await VectorSearch(self.store).search(request, body, physical)
                return (
                    result.model_copy(update={"index_generation": generation})
                    if (request.include_metadata)
                    else result
                )
            response = await self.store.client.search(
                index=physical,
                body=body,
                params={
                    "allow_partial_search_results": "false",
                    # Reuse the same shard copies across pages when the cluster is unchanged.
                    "preference": "search-service-text",
                    "request_timeout": timeout,
                },
            )
        except TransportError as exc:
            if exc.error == "index_not_found_exception":
                raise IndexMissing() from None
            if exc.status_code == 400:
                raise InvalidSearchQuery(
                    "The search criteria or requested page could not be executed."
                ) from None
            raise SearchUnavailable() from None
        except TimeoutError:
            raise SearchUnavailable() from None
        result = convert_search_response(
            response,
            request.pagination,
            highlight_options=options,
            include_highlights=bool(request.query.strip()) or request.mode == "advanced",
            include_metadata=request.include_metadata,
        )
        return (
            result.model_copy(update={"index_generation": generation})
            if (request.include_metadata)
            else result
        )
