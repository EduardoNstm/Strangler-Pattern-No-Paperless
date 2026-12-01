from __future__ import annotations

# SEARCH wire snapshot; exported schemas and checksum fixtures verify compatibility.
import re
from datetime import UTC
from datetime import datetime
from typing import Annotated
from typing import Literal
from typing import Self

from pydantic import AwareDatetime
from pydantic import BaseModel
from pydantic import BeforeValidator
from pydantic import ConfigDict
from pydantic import Field
from pydantic import TypeAdapter
from pydantic import field_validator
from pydantic import model_validator

from documents.search.remote.ast import MAX_TERMS
from documents.search.remote.ast import AdvancedQuery
from documents.search.remote.typed_fields import CustomFieldFilter  # noqa: TC001

TIMESTAMP_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)
TIMESTAMP_ADAPTER = TypeAdapter(AwareDatetime)


def parse_timestamp(value: object) -> object:
    if isinstance(value, str):
        if re.fullmatch(TIMESTAMP_PATTERN, value) is None:
            raise ValueError(
                "Use an RFC 3339 timestamp with a timezone and microsecond precision.",
            )
        return TIMESTAMP_ADAPTER.validate_python(value)
    return value


MAX_INDEX_INTEGER = 2**63 - 1
CONTRACT_VERSION: Literal["1.0"] = "1.0"
CHECKSUM_ALGORITHM: Literal["sha256-canonical-json-v1"] = "sha256-canonical-json-v1"
CHECKSUM_DESCRIPTION = (
    "SHA-256 lowercase hex of the logical projection: document_id and all PUT fields except "
    "source_version. Excludes deleted and all operational metadata. Dates are converted to UTC "
    "as YYYY-MM-DDTHH:MM:SS.ffffff+00:00. tag_ids are sorted unique integers. JSON keys are "
    "sorted, separators are comma/colon without whitespace, nulls are explicit, integers use "
    "decimal notation, Unicode is unescaped UTF-8 without BOM or Unicode normalization. "
    "Escape quotes/backslashes and use \\b, \\t, \\n, \\f, \\r for their controls; other "
    "U+0000..U+001F controls use lowercase \\u00xx. Forward slashes are unescaped. "
    "Text and whitespace are otherwise preserved. public_metadata is omitted when null; when "
    "present it includes every nested default and added is canonical UTC like other timestamps. "
    "Engine-derived public_search is excluded. See tests/fixtures/payload_checksums.json."
)
PayloadChecksum = Annotated[
    str,
    Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description=CHECKSUM_DESCRIPTION,
    ),
]
ManifestChecksum = Annotated[
    str,
    Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description=(
            "SHA-256 of UTF-8 compact JSON containing rows sorted by document_id. "
            "Each row is [document_id,source_version,deleted,payload_checksum]. "
            "Tombstone checksums are null. No operational fields enter this manifest."
        ),
    ),
]
IndexGeneration = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]+$",
        description=(
            "Opaque OpenSearch index UUID, not the alias or configured index name. Changes when "
            "the physical index is recreated. Compare with capabilities for reconciliation."
        ),
    ),
]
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
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class SearchNote(ContractModel):
    note: str
    user: str | None = None


class SearchCustomField(ContractModel):
    name: str
    value: str | None = Field(
        default=None,
        description="Producer's value_for_search, including select labels and typed formatting.",
    )
    field_id: Identifier | None = Field(default=None, exclude_if=lambda v: v is None)
    data_type: Literal["text", "integer", "number", "date", "boolean"] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
    )
    typed_value: str | int | float | bool | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
    )

    @model_validator(mode="after")
    def validate_typed_value(self) -> Self:
        from documents.search.remote.typed_fields import validate_typed

        if self.data_type is None:
            if self.typed_value is not None or self.field_id is not None:
                raise ValueError("Typed fields require field_id and data_type.")
        else:
            if self.field_id is None:
                raise ValueError("Typed fields require a stable field_id.")
            if self.typed_value is not None:
                validate_typed(self.data_type, self.typed_value)
        return self


class SearchBarcode(ContractModel):
    value: str
    format: str


class PublicSearchMetadata(ContractModel):
    """Optional complete replacement of public-search metadata, never dynamic JSON."""

    correspondent: str | None = None
    document_type: str | None = None
    storage_path: str | None = None
    storage_path_id: Identifier | None = None
    original_filename: str | None = None
    tag: list[str] = Field(default_factory=list)
    checksum: Annotated[str, Field(max_length=128)] | None = None
    asn: Annotated[int, Field(ge=0, le=MAX_INDEX_INTEGER)] | None = None
    page_count: Annotated[int, Field(ge=0, le=MAX_INDEX_INTEGER)] | None = None
    added: Timestamp | None = None
    notes: list[SearchNote] = Field(default_factory=list)
    custom_fields: list[SearchCustomField] = Field(default_factory=list)
    barcodes: list[SearchBarcode] = Field(default_factory=list)

    @field_validator("added")
    @classmethod
    def validate_added_utc_range(cls, value: datetime | None) -> datetime | None:
        if value is not None:
            try:
                value.astimezone(UTC)
            except OverflowError:
                raise ValueError(
                    "The UTC timestamp must be within years 0001 through 9999.",
                ) from None
        return value

    @model_validator(mode="after")
    def validate_text(self) -> Self:
        ids = [
            item.field_id for item in self.custom_fields if item.field_id is not None
        ]
        if len(ids) != len(set(ids)):
            raise ValueError("Typed custom field IDs must be unique per document.")

        def check(value: object) -> None:
            if isinstance(value, str) and any(
                0xD800 <= ord(c) <= 0xDFFF for c in value
            ):
                raise ValueError("Text must contain Unicode scalar values.")
            if isinstance(value, dict):
                for item in value.values():
                    check(item)
            elif isinstance(value, list):
                for item in value:
                    check(item)

        check(self.model_dump())
        return self


class IndexDocumentRequest(ContractModel):
    title: Annotated[str, Field(min_length=1, pattern=r"\S")]
    content: Annotated[str, Field(description="OCR text. An empty string is allowed.")]
    created_at: Timestamp
    modified_at: Timestamp
    correspondent_id: Identifier | None = Field(
        description="Required. Null clears the correspondent in the indexed state.",
    )
    document_type_id: Identifier | None = Field(
        description="Required. Null clears the document type in the indexed state.",
    )
    tag_ids: list[Identifier] = Field(
        description="Required. An empty list clears tags. Projected as sorted unique IDs.",
    )
    owner_id: Identifier | None = Field(
        description="Required. Null represents a document without an owner.",
    )
    source_version: SourceVersion
    public_metadata: PublicSearchMetadata | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Optional public-search projection. Null/omitted means no public metadata. "
            "Omitted from checksum v1 when null to preserve existing producer receipts. "
            "A non-null object is included with all explicit nested defaults."
        ),
    )

    @field_validator("title", "content")
    @classmethod
    def validate_unicode(cls, value: str) -> str:
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise ValueError(
                "Text must contain Unicode scalar values, without lone surrogates.",
            )
        return value

    @field_validator("created_at", "modified_at")
    @classmethod
    def validate_utc_range(cls, value: datetime) -> datetime:
        try:
            value.astimezone(UTC)
        except OverflowError:
            raise ValueError(
                "The UTC timestamp must be within years 0001 through 9999.",
            ) from None
        return value


class IndexDocumentResponse(ContractModel):
    document_id: Identifier
    source_version: SourceVersion
    status: Literal["completed"]
    payload_checksum: PayloadChecksum
    index_generation: IndexGeneration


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
    checksum_algorithm: Literal["sha256-canonical-json-v1"] = Field(
        description=CHECKSUM_DESCRIPTION,
    )
    capabilities: ImplementedCapabilities
    search_features: SearchFeatures | None = None


class SearchFeatures(ContractModel):
    public_query_contract_version: Literal[1] | None = None
    substring_filters: bool = False
    search_language: Literal["none", "English", "Portuguese"] = "none"
    modes: list[Literal["lexical", "simple", "title", "advanced"]]
    ast_versions: list[int]
    legacy_public_equivalence: bool = False
    external: bool = False
    max_depth: int = 8
    max_nodes: int = 64
    max_complexity: int = 256
    max_simple_terms: int = MAX_TERMS
    wildcard_syntax: Literal["literal-star-question"] = "literal-star-question"
    typed_custom_field_filters: bool = False
    relative_dates: bool = False
    stemming: bool = False
    advanced_cjk: bool = False
    public_highlights: bool = False
    suggest: bool = False
    similar: bool = False
    inventory: bool = False
    rebuild: bool = False
    strategies: list[Literal["lexical", "semantic", "hybrid"]] = Field(
        default=["lexical"],
    )
    embedding_model: str | None = None
    hybrid_combination: Literal["rrf-60"] = "rrf-60"
    hybrid_candidate_window: int = 1000
    vector_modes: list[Literal["lexical"]] = ["lexical"]
    embedding_dimensions: int = 384
    embedding_normalization: Literal["l2"] = "l2"
    wildcard_versions: list[Literal["literal-star-question", "glob-brackets-v1"]] = [
        "literal-star-question",
        "glob-brackets-v1",
    ]
    max_simple_cjk_bigrams: int = 64
    advanced_timestamp_precision: Literal["microseconds"] = "microseconds"


class TextPredicate(ContractModel):
    fields: list[Literal["title", "content", "correspondent"]] = Field(
        min_length=1, max_length=3,
    )
    lookup: Literal["icontains", "istartswith", "iendswith", "iexact"] = "icontains"
    value: str = Field(min_length=1, max_length=4096)

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        if len(set(self.fields)) != len(self.fields) or any(
            0xD800 <= ord(c) <= 0xDFFF for c in self.value
        ):
            raise ValueError("Invalid literal text predicate.")
        return self


class SearchFilters(ContractModel):
    text: list[TextPredicate] = Field(
        default_factory=list, max_length=32, exclude_if=lambda v: not v,
    )
    custom_fields: list[CustomFieldFilter] = Field(
        default_factory=list,
        max_length=32,
        exclude_if=lambda v: not v,
    )
    correspondent_ids: list[Identifier] = Field(
        default_factory=list,
        description="Exact IDs, OR within this field. Empty omits the filter.",
    )
    document_type_ids: list[Identifier] = Field(
        default_factory=list,
        description="Exact IDs, OR within this field. Empty omits the filter.",
    )
    tag_ids: list[Identifier] = Field(
        default_factory=list,
        description="ALL selected tag IDs are required. Empty omits the filter. Groups use AND.",
    )
    created_at_from: Timestamp | None = Field(
        default=None,
        description="Inclusive lower bound at the index's millisecond precision.",
    )
    created_at_to: Timestamp | None = Field(
        default=None,
        description="Inclusive upper bound at the index's millisecond precision.",
    )

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        if (
            self.created_at_from is not None
            and self.created_at_to is not None
            and self.created_at_from > self.created_at_to
        ):
            raise ValueError(
                "created_at_from must be earlier than or equal to created_at_to.",
            )
        return self

    def has_filters(self) -> bool:
        return any(
            (
                self.text,
                self.correspondent_ids,
                self.custom_fields,
                self.document_type_ids,
                self.tag_ids,
                self.created_at_from is not None,
                self.created_at_to is not None,
            ),
        )


class SearchSort(ContractModel):
    field: Literal["relevance", "document_id", "title", "created_at", "modified_at"] = (
        Field(
            default="relevance",
            description=(
                "Title uses the normalized keyword subfield. Missing values sort last. Ties use "
                "document_id ascending. Filter-only relevance scores are zero."
            ),
        )
    )
    direction: Literal["asc", "desc"] = "desc"


class Pagination(ContractModel):
    page: PageNumber = 1
    page_size: PageSize = 20


class AuthorizationScope(ContractModel):
    allowed_document_ids: list[Identifier] = Field(
        max_length=65536,
        description=(
            "Required allowlist. An empty list permits no documents. This field conveys no trust "
            "by itself. Enforced before counting and pagination. Only an authenticated service "
            "granted the operation's read, suggest or similar permission may supply this scope. "
            "Paperless remains responsible for "
            "computing the user's permitted document IDs; no administrative bypass is supported."
        ),
    )


class SearchRequest(ContractModel):
    strategy: Literal["lexical", "semantic", "hybrid"] = Field(
        default="lexical",
        exclude_if=lambda v: v == "lexical",
    )
    include_metadata: bool = Field(default=False, exclude_if=lambda v: not v)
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
    mode: Literal["lexical", "simple", "title", "advanced"] = Field(
        default="lexical",
        exclude_if=lambda value: value == "lexical",
        description="Explicit opt-in; omitted preserves the original internal lexical search.",
    )
    ast: AdvancedQuery | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    filters: SearchFilters = Field(default_factory=SearchFilters)
    sort: SearchSort = Field(default_factory=SearchSort)
    pagination: Pagination = Field(default_factory=Pagination)
    authorization_scope: AuthorizationScope

    @model_validator(mode="after")
    def validate_query(self) -> Self:
        if self.strategy != "lexical" and (
            self.mode != "lexical"
            or not self.query.strip()
            or self.sort.field != "relevance"
            or self.sort.direction != "desc"
        ):
            raise ValueError(
                "Vector strategies require text and relevance sorting, without AST.",
            )
        if self.mode == "advanced":
            if self.ast is None or self.query:
                raise ValueError(
                    "Advanced mode requires ast and an empty query string.",
                )
            return self
        if self.ast is not None:
            raise ValueError("ast is only valid in advanced mode.")
        if self.mode in {"simple", "title"} and len(self.query.split()) > MAX_TERMS:
            raise ValueError("Simple/title queries exceed the term limit.")
        if any(0xD800 <= ord(c) <= 0xDFFF for c in self.query):
            raise ValueError("Text must contain Unicode scalar values.")
        if not self.query.strip() and not self.filters.has_filters():
            raise ValueError(
                "A textual query or at least one metadata filter is required.",
            )
        return self


class HighlightSpan(ContractModel):
    start: Annotated[
        int,
        Field(
            ge=0,
            description="Inclusive Unicode code-point offset in fragment, not UTF-16.",
        ),
    ]
    end: Annotated[
        int,
        Field(
            gt=0,
            description="Exclusive Unicode code-point offset in fragment, not UTF-16.",
        ),
    ]

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError("The highlight end must be greater than its start.")
        return self


class Highlight(ContractModel):
    field: Literal["title", "content"]
    fragment: Annotated[
        str,
        Field(description="Plain text, to be rendered as text by consumers."),
    ]
    spans: list[HighlightSpan]

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if any(span.end > len(self.fragment) for span in self.spans):
            raise ValueError("Highlight spans must be contained in the fragment.")
        return self


class SearchResult(ContractModel):
    source_version: SourceVersion | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
    )
    indexed_at: Timestamp | None = Field(default=None, exclude_if=lambda v: v is None)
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
    total_relation: Literal["eq", "gte"] = Field(
        default="eq",
        exclude_if=lambda v: v == "eq",
    )


class SearchResponse(ContractModel):
    index_generation: IndexGeneration | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
    )
    results: list[SearchResult]
    pagination: ResultPagination


class ErrorDetail(ContractModel):
    code: str
    message: str
    details: None = None
    request_id: str


class ErrorResponse(ContractModel):
    error: ErrorDetail


class SuggestRequest(ContractModel):
    query: Annotated[str, Field(min_length=2, max_length=100, pattern=r"\S")]
    limit: Annotated[int, Field(ge=1, le=20)] = 10
    authorization_scope: AuthorizationScope

    @field_validator("query")
    @classmethod
    def validate_unicode(cls, value: str) -> str:
        return IndexDocumentRequest.validate_unicode(value)


class SuggestResponse(ContractModel):
    suggestions: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        max_length=20,
    )
    index_generation: IndexGeneration

    @field_validator("suggestions")
    @classmethod
    def unique(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("Suggestions must be unique.")
        return value


class SimilarRequest(ContractModel):
    filters: SearchFilters = Field(
        default_factory=SearchFilters, exclude_if=lambda v: not v.has_filters(),
    )
    document_id: Identifier
    pagination: Pagination = Field(default_factory=Pagination)
    authorization_scope: AuthorizationScope


class InventoryRequest(ContractModel):
    page_size: Annotated[int, Field(ge=1, le=1000)] = 100
    cursor: Annotated[str, Field(min_length=1, max_length=16384)] | None = None
    include_deleted: bool = False
    index_generation: IndexGeneration | None = None


class InventoryItem(ContractModel):
    document_id: Identifier
    source_version: SourceVersion
    payload_checksum: PayloadChecksum | None
    deleted: bool


class InventoryResponse(ContractModel):
    index_generation: IndexGeneration
    items: list[InventoryItem]
    next_cursor: str | None


class PrepareRebuildRequest(ContractModel):
    expected_active_generation: IndexGeneration
    require_public_metadata: bool = True


class RebuildResponse(ContractModel):
    index_generation: IndexGeneration
    source_generation: IndexGeneration
    schema_version: int
    status: Literal["prepared", "verified", "active"]
    manifest_checksum: ManifestChecksum | None = None
    documents: int = 0
    tombstones: int = 0


class ActivateRebuildRequest(ContractModel):
    expected_active_generation: IndexGeneration
    manifest_checksum: ManifestChecksum


class BackfillRevision(ContractModel):
    document_id: Identifier
    source_version: SourceVersion
    document: IndexDocumentRequest | None

    @model_validator(mode="after")
    def same_version(self) -> Self:
        if self.document and self.document.source_version != self.source_version:
            raise ValueError("The envelope and document revisions must agree.")
        return self


class RebuildLockResponse(ContractModel):
    operation_id: str | None
    created_at: Timestamp | None
    active_generation: IndexGeneration


class RecoverRebuildRequest(ContractModel):
    operation_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    expected_active_generation: IndexGeneration
    failed_administrator_fenced: Literal[True]
