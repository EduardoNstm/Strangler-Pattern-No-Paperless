"""HTTP integration with the internal Search Service."""

from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.schemas import CapabilitiesResponse
from documents.search.remote.schemas import DocumentPayload
from documents.search.remote.schemas import IndexResult
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchFilters
from documents.search.remote.schemas import SearchHit
from documents.search.remote.schemas import SearchPagination
from documents.search.remote.schemas import SearchQuery
from documents.search.remote.schemas import SearchResponse
from documents.search.remote.schemas import SearchSort

__all__ = [
    "CapabilitiesResponse",
    "DocumentPayload",
    "IndexResult",
    "SearchAuthorizationScope",
    "SearchClient",
    "SearchFilters",
    "SearchHit",
    "SearchPagination",
    "SearchQuery",
    "SearchResponse",
    "SearchServiceConfig",
    "SearchSort",
]
