"""Execute scoped searches using the existing store's client, alias and lifecycle."""

from opensearchpy import TransportError

from search_service.contracts import SearchRequest, SearchResponse
from search_service.errors import IndexMissing, InvalidSearchQuery, SearchUnavailable
from search_service.infrastructure.opensearch.highlights import HighlightOptions
from search_service.infrastructure.opensearch.query import build_text_query
from search_service.infrastructure.opensearch.results import convert_search_response
from search_service.infrastructure.opensearch.store import OpenSearchStore


class OpenSearchTextSearch:
    def __init__(self, store: OpenSearchStore) -> None:
        self.store = store

    async def search(self, request: SearchRequest) -> SearchResponse:
        timeout = self.store.settings.opensearch_timeout_seconds
        options = HighlightOptions(
            fragment_size=self.store.settings.snippet_fragment_size,
            max_fragments=self.store.settings.snippet_max_fragments,
        )
        body = build_text_query(request, timeout_seconds=timeout, highlight_options=options)
        try:
            await self.store.initialize()
            response = await self.store.client.search(
                index=self.store.alias,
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
        return convert_search_response(
            response,
            request.pagination,
            highlight_options=options,
            include_highlights=bool(request.query.strip()),
        )
