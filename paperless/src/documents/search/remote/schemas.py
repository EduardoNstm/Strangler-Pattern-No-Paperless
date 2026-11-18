"""Typed DTOs for the internal HTTP integration.

Queries follow SEARCH's contracts.py (SEARCH-02 through SEARCH-05). Indexing
retains PAPERLESS-01's receipt contract and is independent of query authorization.
"""

from datetime import date
from typing import Annotated
from typing import Literal
from typing import Self

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator

from documents.search.remote.exceptions import SearchScopeTooLargeError

DocumentId = Annotated[int, Field(gt=0)]
SearchDocumentId = Annotated[int, Field(gt=0, le=2**63 - 1)]
Version = Annotated[int, Field(ge=1)]

# SEARCH uses one OpenSearch terms clause with the default index.max_terms_count.
# https://docs.opensearch.org/latest/query-dsl/term/terms/
MAX_SEARCH_SCOPE_IDS = 65_536
# A local transport budget. SEARCH currently declares no HTTP body-size limit.
MAX_SEARCH_REQUEST_BYTES = 2 * 1024 * 1024


class ContractModel(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        revalidate_instances="always",
        hide_input_in_errors=True,
        allow_inf_nan=False,
    )

    def __repr_args__(self) -> list[tuple[str | None, object]]:
        # Avoid exposing OCR text, query scopes or snippets in incidental reprs.
        return []


class DocumentPayload(ContractModel):
    document_id: DocumentId
    version: Version
    title: str
    content: str
    created: date
    modified: AwareDatetime | None = None
    correspondent: str | None = None
    document_type: str | None = None
    tags: list[str] = Field(default_factory=list)


class SearchFilters(ContractModel):
    correspondent_ids: list[SearchDocumentId] = Field(default_factory=list)
    document_type_ids: list[SearchDocumentId] = Field(default_factory=list)
    tag_ids: list[SearchDocumentId] = Field(default_factory=list)
    created_at_from: AwareDatetime | None = None
    created_at_to: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        if (
            self.created_at_from
            and self.created_at_to
            and self.created_at_from > self.created_at_to
        ):
            raise ValueError("Invalid created date range.")
        return self


class SearchSort(ContractModel):
    field: Literal["relevance", "document_id", "title", "created_at", "modified_at"] = (
        "relevance"
    )
    direction: Literal["asc", "desc"] = "desc"


class SearchPagination(ContractModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)


class SearchQuery(ContractModel):
    """Query criteria. The backend supplies authorization separately."""

    query: str = Field(max_length=4096)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    sort: SearchSort = Field(default_factory=SearchSort)
    pagination: SearchPagination = Field(default_factory=SearchPagination)

    @model_validator(mode="after")
    def validate_query(self) -> Self:
        if not self.query.strip() and not any(self.filters.model_dump().values()):
            raise ValueError("A textual query or metadata filter is required.")
        if self.pagination.page * self.pagination.page_size > 10_000:
            raise ValueError("The requested page exceeds the SEARCH result window.")
        return self


class SearchAuthorizationScope(ContractModel):
    """Immutable backend scope, bound to a user locally. Only IDs go on the wire."""

    user_id: SearchDocumentId = Field(exclude=True)
    allowed_document_ids: tuple[SearchDocumentId, ...]

    @field_validator("allowed_document_ids")
    @classmethod
    def normalize_ids(cls, ids: tuple[int, ...]) -> tuple[int, ...]:
        unique_ids = tuple(dict.fromkeys(ids))
        if len(unique_ids) > MAX_SEARCH_SCOPE_IDS:
            raise SearchScopeTooLargeError(
                "Search authorization scope exceeds the supported ID limit.",
            )
        return unique_ids


class SearchRequest(SearchQuery):
    authorization_scope: SearchAuthorizationScope


class SearchHighlightSpan(ContractModel):
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError("Invalid highlight span.")
        return self


class SearchHighlight(ContractModel):
    field: Literal["title", "content"]
    fragment: str
    spans: list[SearchHighlightSpan]

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if any(span.end > len(self.fragment) for span in self.spans):
            raise ValueError("Invalid highlight bounds.")
        return self


class SearchHit(ContractModel):
    document_id: SearchDocumentId
    score: float | None = None
    snippet: str | None = None
    highlights: list[SearchHighlight] = Field(default_factory=list)


class SearchResultPagination(SearchPagination):
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)


class SearchResponse(ContractModel):
    results: list[SearchHit]
    pagination: SearchResultPagination


class DocumentReceipt(ContractModel):
    document_id: DocumentId
    version: Version | None = None


class IndexResult(ContractModel):
    document_id: DocumentId
    version: Version | None
    status: Literal["completed", "accepted"]
    status_code: int
    request_id: str | None
