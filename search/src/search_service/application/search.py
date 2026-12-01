"""Shared search use case and fail-closed authorization boundary."""

from typing import Protocol

from search_service.contracts import Pagination, ResultPagination, SearchRequest, SearchResponse
from search_service.errors import InvalidSearchQuery

# SEARCH-03 uses OpenSearch's default result window. Do not raise this by changing the index.
MAX_RESULT_WINDOW = 10_000


def validate_result_window(pagination: Pagination) -> None:
    if pagination.page * pagination.page_size > MAX_RESULT_WINDOW:
        raise InvalidSearchQuery("The requested page exceeds the 10000-result search window.")


class TextSearch(Protocol):
    async def search(self, request: SearchRequest) -> SearchResponse: ...

    async def get_generation(self) -> str: ...


class DocumentSearcher:
    def __init__(self, backend: TextSearch) -> None:
        self.backend = backend

    async def __call__(self, query: SearchRequest) -> SearchResponse:
        validate_result_window(query.pagination)
        if query.authorization_scope.allowed_document_ids:
            return await self.backend.search(query)
        return SearchResponse(
            # Empty scopes still need the active generation for Paperless's
            # external-read validation. Read metadata without querying documents.
            index_generation=(
                await self.backend.get_generation() if query.include_metadata else None
            ),
            results=[],
            pagination=ResultPagination(**query.pagination.model_dump(), total=0),
        )
