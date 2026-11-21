"""Strict producer DTOs with a Django-bound authorization scope."""

from typing import Annotated
from typing import Literal
from typing import Self

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator

from documents.search.remote.ast import AdvancedQuery
from documents.search.remote.exceptions import SearchScopeTooLargeError
from documents.search.remote.wire import PublicSearchMetadata
from documents.search.remote.wire import SearchFeatures
from documents.search.remote.wire import TextPredicate

DocumentId = Annotated[int, Field(gt=0, le=2**63 - 1)]
SearchDocumentId = Annotated[int, Field(gt=0, le=2**63 - 1)]
Version = Annotated[int, Field(ge=1, le=2**63 - 1)]
PayloadChecksum = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
IndexGeneration = Annotated[str, Field(min_length=1, max_length=128)]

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
    title: str = Field(min_length=1, pattern=r"\S")
    content: str
    created_at: AwareDatetime
    modified_at: AwareDatetime
    correspondent_id: DocumentId | None
    document_type_id: DocumentId | None
    tag_ids: list[DocumentId]
    owner_id: DocumentId | None
    source_version: Version
    public_metadata: PublicSearchMetadata | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )

    @field_validator("title", "content")
    @classmethod
    def validate_unicode(cls, value: str) -> str:
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ValueError("Text must contain Unicode scalar values.")
        return value


class SearchFilters(ContractModel):
    text: list[TextPredicate] = Field(
        default_factory=list, max_length=32, exclude_if=lambda v: not v,
    )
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

    strategy: Literal["lexical", "semantic", "hybrid"] = Field(
        default="lexical",
        exclude_if=lambda value: value == "lexical",
    )
    include_metadata: bool = Field(default=False, exclude_if=lambda value: not value)
    query: str = Field(max_length=4096)
    mode: Literal["lexical", "simple", "title", "advanced"] = Field(
        default="lexical",
        exclude_if=lambda value: value == "lexical",
    )
    ast: AdvancedQuery | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    filters: SearchFilters = Field(default_factory=SearchFilters)
    sort: SearchSort = Field(default_factory=SearchSort)
    pagination: SearchPagination = Field(default_factory=SearchPagination)

    @model_validator(mode="after")
    def validate_query(self) -> Self:
        if self.strategy != "lexical" and (
            self.mode != "lexical"
            or not self.query.strip()
            or self.sort.field != "relevance"
            or self.sort.direction != "desc"
        ):
            raise ValueError(
                "Vector strategies require lexical text and descending relevance.",
            )
        if self.mode == "advanced":
            if self.ast is None or self.query:
                raise ValueError(
                    "Advanced mode requires ast and an empty query string.",
                )
        elif self.ast is not None:
            raise ValueError("ast is only valid in advanced mode.")
        if self.mode in {"simple", "title"} and len(self.query.split()) > 32:
            raise ValueError("Simple/title queries exceed the term limit.")
        if (
            self.mode != "advanced"
            and not self.query.strip()
            and not any(self.filters.model_dump().values())
        ):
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
    source_version: Version | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    indexed_at: AwareDatetime | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    document_id: SearchDocumentId
    score: float | None = None
    snippet: str | None = None
    highlights: list[SearchHighlight] = Field(default_factory=list)


class SearchResultPagination(SearchPagination):
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    total_relation: Literal["eq", "gte"] = Field(
        default="eq",
        exclude_if=lambda value: value == "eq",
    )


class SearchResponse(ContractModel):
    index_generation: IndexGeneration | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    results: list[SearchHit]
    pagination: SearchResultPagination


class DocumentRevision(ContractModel):
    document_id: DocumentId
    source_version: Version


class DocumentReceipt(DocumentRevision):
    status: Literal["completed"]
    payload_checksum: PayloadChecksum
    index_generation: IndexGeneration


class IndexResult(DocumentRevision):
    status: Literal["completed"]
    status_code: int
    request_id: str | None
    payload_checksum: PayloadChecksum | None = None
    index_generation: IndexGeneration | None = None

    @model_validator(mode="after")
    def validate_confirmation(self) -> Self:
        if self.status_code == 200:
            if self.payload_checksum is None or self.index_generation is None:
                raise ValueError("A PUT confirmation requires checksum and generation.")
        elif (
            self.status_code != 204
            or self.payload_checksum is not None
            or self.index_generation is not None
        ):
            raise ValueError("Invalid indexing confirmation.")
        return self


class ImplementedCapabilities(ContractModel):
    synchronous_indexing: bool
    persistent_tombstones: bool
    monotonic_source_versions: bool
    idempotent_replay: bool
    payload_checksum: bool
    authorization_before_pagination: bool


class CapabilitiesResponse(ContractModel):
    contract_version: Literal["1.0"]
    schema_version: Annotated[int, Field(gt=0)]
    index_generation: IndexGeneration
    checksum_algorithm: Literal["sha256-canonical-json-v1"]
    capabilities: ImplementedCapabilities
    search_features: SearchFeatures | None = None
