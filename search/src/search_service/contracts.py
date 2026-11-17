import re
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

TIMESTAMP_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)
TIMESTAMP_ADAPTER = TypeAdapter(AwareDatetime)


def parse_timestamp(value: object) -> object:
    if isinstance(value, str):
        if re.fullmatch(TIMESTAMP_PATTERN, value) is None:
            raise ValueError("Use an RFC 3339 timestamp with a timezone and microsecond precision.")
        return TIMESTAMP_ADAPTER.validate_python(value)
    return value


MAX_INDEX_INTEGER = 2**63 - 1
Identifier = Annotated[int, Field(strict=True, gt=0, le=MAX_INDEX_INTEGER)]
SourceVersion = Annotated[
    int,
    Field(
        strict=True,
        gt=0,
        le=MAX_INDEX_INTEGER,
        description=(
            "Monotonically increasing source revision for this document, shared by upserts and "
            "deletions. The producer supplies it. Older revisions and conflicting replays "
            "return 409."
        ),
    ),
]
Timestamp = Annotated[
    AwareDatetime,
    BeforeValidator(parse_timestamp),
    Field(
        description=(
            "RFC 3339 timestamp with T, Z or a numeric timezone, and up to six fraction digits."
        ),
        json_schema_extra={"pattern": TIMESTAMP_PATTERN},
    ),
]
PageNumber = Annotated[int, Field(strict=True, ge=1)]
PageSize = Annotated[int, Field(strict=True, ge=1, le=100)]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class IndexDocumentRequest(ContractModel):
    title: Annotated[str, Field(min_length=1, pattern=r"\S")]
    content: Annotated[str, Field(description="OCR text. An empty string is allowed.")]
    created_at: Timestamp
    modified_at: Timestamp
    correspondent_id: Identifier | None = Field(
        default=None, description="Omission or null clears the correspondent in the indexed state."
    )
    document_type_id: Identifier | None = Field(
        default=None, description="Omission or null clears the document type in the indexed state."
    )
    tag_ids: list[Identifier] = Field(
        default_factory=list, description="Omission or an empty list clears the indexed tags."
    )
    owner_id: Identifier | None = Field(
        default=None, description="Omission or null represents a document without an owner."
    )
    source_version: SourceVersion


class IndexDocumentResponse(ContractModel):
    document_id: Identifier
    status: Literal["accepted"]


class SearchFilters(ContractModel):
    correspondent_ids: list[Identifier] = Field(
        default_factory=list, description="Exact IDs, OR within this field. Empty omits the filter."
    )
    document_type_ids: list[Identifier] = Field(
        default_factory=list, description="Exact IDs, OR within this field. Empty omits the filter."
    )
    tag_ids: list[Identifier] = Field(
        default_factory=list,
        description="ALL selected tag IDs are required. Empty omits the filter. Groups use AND.",
    )
    created_at_from: Timestamp | None = Field(
        default=None, description="Inclusive lower bound at the index's millisecond precision."
    )
    created_at_to: Timestamp | None = Field(
        default=None, description="Inclusive upper bound at the index's millisecond precision."
    )

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        if (
            self.created_at_from is not None
            and self.created_at_to is not None
            and self.created_at_from > self.created_at_to
        ):
            raise ValueError("created_at_from must be earlier than or equal to created_at_to.")
        return self

    def has_filters(self) -> bool:
        return any(
            (
                self.correspondent_ids,
                self.document_type_ids,
                self.tag_ids,
                self.created_at_from is not None,
                self.created_at_to is not None,
            )
        )


class SearchSort(ContractModel):
    field: Literal["relevance", "document_id", "title", "created_at", "modified_at"] = Field(
        default="relevance",
        description=(
            "Title uses the normalized keyword subfield. Missing values sort last. Ties use "
            "document_id ascending. Filter-only relevance scores are zero."
        ),
    )
    direction: Literal["asc", "desc"] = "desc"


class Pagination(ContractModel):
    page: PageNumber = 1
    page_size: PageSize = 20


class AuthorizationScope(ContractModel):
    allowed_document_ids: list[Identifier] = Field(
        description=(
            "Required allowlist. An empty list permits no documents. This field conveys no trust "
            "by itself. Enforced before counting and pagination. Only an authenticated service "
            "granted search:read may supply this scope. Paperless remains responsible for "
            "computing the user's permitted document IDs; no administrative bypass is supported."
        )
    )


class SearchRequest(ContractModel):
    query: Annotated[
        str,
        Field(
            max_length=4096,
            description=(
                "Unicode text, preserved verbatim. Empty or whitespace-only text requests a "
                "filter-only search and requires at least one nonempty metadata filter."
            ),
        ),
    ]
    filters: SearchFilters = Field(default_factory=SearchFilters)
    sort: SearchSort = Field(default_factory=SearchSort)
    pagination: Pagination = Field(default_factory=Pagination)
    authorization_scope: AuthorizationScope

    @model_validator(mode="after")
    def validate_query(self) -> Self:
        if not self.query.strip() and not self.filters.has_filters():
            raise ValueError("A textual query or at least one metadata filter is required.")
        return self


class HighlightSpan(ContractModel):
    start: Annotated[
        int, Field(ge=0, description="Inclusive Unicode code-point offset in fragment, not UTF-16.")
    ]
    end: Annotated[
        int, Field(gt=0, description="Exclusive Unicode code-point offset in fragment, not UTF-16.")
    ]

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError("The highlight end must be greater than its start.")
        return self


class Highlight(ContractModel):
    field: Literal["title", "content"]
    fragment: Annotated[str, Field(description="Plain text, to be rendered as text by consumers.")]
    spans: list[HighlightSpan]

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if any(span.end > len(self.fragment) for span in self.spans):
            raise ValueError("Highlight spans must be contained in the fragment.")
        return self


class SearchResult(ContractModel):
    document_id: Identifier
    score: Annotated[float, Field(allow_inf_nan=False)] | None = None
    snippet: str | None = Field(
        default=None,
        description=(
            "Plain text from the first eligible native OCR fragment, or a matching title fragment. "
            "Bounded by service settings; null for filter-only queries or absent fragments. "
            "Render as text, never as trusted HTML."
        ),
    )
    highlights: list[Highlight] = Field(
        default_factory=list,
        description=(
            "Bounded native matches, OCR first. Spans use Unicode code points relative to each "
            "plain-text fragment. Empty for filter-only queries or absent fragments."
        ),
    )


class ResultPagination(Pagination):
    page: PageNumber
    page_size: PageSize
    total: Annotated[int, Field(ge=0)]


class SearchResponse(ContractModel):
    results: list[SearchResult]
    pagination: ResultPagination


class ErrorDetail(ContractModel):
    code: str
    message: str
    details: None = None
    request_id: str


class ErrorResponse(ContractModel):
    error: ErrorDetail
