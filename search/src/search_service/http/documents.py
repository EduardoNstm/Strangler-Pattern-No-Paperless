from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BeforeValidator

from search_service.application.documents import DeleteDocument, IndexDocument, SearchDocuments
from search_service.contracts import (
    ErrorResponse,
    Identifier,
    IndexDocumentRequest,
    IndexDocumentResponse,
    SearchRequest,
    SearchResponse,
    SourceVersion,
)
from search_service.http.security import AuthorizedServiceRoute, RequireServicePermission
from search_service.security import ServicePermission


def parse_http_integer(value: object) -> object:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return value


HttpIdentifier = Annotated[Identifier, BeforeValidator(parse_http_integer)]
HttpSourceVersion = Annotated[SourceVersion, BeforeValidator(parse_http_integer)]

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {
        "model": ErrorResponse,
        "description": "UNAUTHORIZED. Missing, malformed or invalid service credential.",
        "headers": {"WWW-Authenticate": {"schema": {"type": "string", "const": "Bearer"}}},
    },
    403: {"model": ErrorResponse, "description": "FORBIDDEN. Insufficient service permissions."},
    409: {
        "model": ErrorResponse,
        "description": "VERSION_CONFLICT. Stale or conflicting revision.",
    },
    405: {"model": ErrorResponse, "description": "METHOD_NOT_ALLOWED. See the Allow header."},
    422: {
        "model": ErrorResponse,
        "description": (
            "INVALID_PAYLOAD for malformed JSON or a missing/non-object body, INVALID_PARAMETER "
            "for invalid path/query parameters, VALIDATION_ERROR for DTO validation failures, "
            "or INVALID_SEARCH_QUERY for unsupported query complexity or pagination depth."
        ),
    },
    500: {
        "model": ErrorResponse,
        "description": "CONTRACT_VALIDATION_ERROR for invalid use-case output, or INTERNAL_ERROR.",
    },
    501: {"model": ErrorResponse, "description": "OPERATION_NOT_SUPPORTED. Use case unavailable."},
    503: {
        "model": ErrorResponse,
        "description": (
            "SEARCH_UNAVAILABLE, SEARCH_EXECUTION_FAILED, INDEX_MISSING, INDEX_INCOMPATIBLE "
            "or INDEX_WRITE_FAILED. "
            "Persistence was not confirmed. Retrying the same revision is safe."
        ),
    },
}

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal"],
    responses=ERROR_RESPONSES,
    route_class=AuthorizedServiceRoute,
)


def get_index_document(request: Request) -> IndexDocument:
    return cast(IndexDocument, request.app.state.index_document)


def get_delete_document(request: Request) -> DeleteDocument:
    return cast(DeleteDocument, request.app.state.delete_document)


def get_search_documents(request: Request) -> SearchDocuments:
    return cast(SearchDocuments, request.app.state.search_documents)


async def validate_write_query(request: Request) -> None:
    allowed = {"source_version"} if request.method == "DELETE" else set()
    names = [name for name, _ in request.query_params.multi_items()]
    if set(names) - allowed or len(names) != len(set(names)):
        raise RequestValidationError(
            [
                {
                    "loc": ("query",),
                    "type": "extra_forbidden",
                    "msg": "Unexpected or repeated parameter.",
                }
            ]
        )


@router.put(
    "/index/documents/{document_id}",
    operation_id="index_document",
    status_code=200,
    response_model=IndexDocumentResponse,
    summary="Upsert a complete document revision",
    dependencies=[
        Depends(RequireServicePermission(ServicePermission.INDEX)),
        Depends(validate_write_query),
    ],
    description=(
        "Internal service contract for creation and complete replacement. A 200 response means "
        "OpenSearch confirmed persistence and refresh; status is completed. The receipt binds "
        "document_id, source_version, payload_checksum and the physical index_generation. "
        "The document ID is exclusively in the path and every body field is required. "
        "Repeating an identical logical revision is "
        "idempotent; older revisions or different content at the same revision return 409. "
        "Requires search:index."
    ),
)
async def index_document(
    document_id: Annotated[HttpIdentifier, Path(description="Positive Paperless document ID.")],
    document: IndexDocumentRequest,
    index: Annotated[IndexDocument, Depends(get_index_document)],
) -> IndexDocumentResponse:
    return await index(document_id, document)


@router.delete(
    "/index/documents/{document_id}",
    operation_id="delete_document",
    status_code=204,
    response_class=Response,
    summary="Delete a document revision idempotently",
    dependencies=[
        Depends(RequireServicePermission(ServicePermission.DELETE)),
        Depends(validate_write_query),
    ],
    description=(
        "Internal service contract. Supply source_version in the query string, using the same "
        "monotonic revision sequence as upserts. Repeating a deletion must be idempotent. A 204 "
        "response means a persistent tombstone replaced the source and is excluded from the "
        "active alias. Older revisions or a conflicting operation at the same revision return 409. "
        "Requires search:delete."
    ),
)
async def delete_document(
    document_id: Annotated[HttpIdentifier, Path(description="Positive Paperless document ID.")],
    source_version: Annotated[HttpSourceVersion, Query()],
    delete: Annotated[DeleteDocument, Depends(get_delete_document)],
) -> Response:
    await delete(document_id, source_version)
    return Response(status_code=204)


@router.post(
    "/search",
    operation_id="search_documents",
    response_model=SearchResponse,
    summary="Query documents within an explicit authorization scope",
    dependencies=[Depends(RequireServicePermission(ServicePermission.READ))],
    description=(
        "Internal service contract. Text search uses title and OCR content with native relevance. "
        "Metadata groups combine with AND, correspondent/type IDs with OR, and tags with ALL. "
        "Creation date bounds are inclusive at indexed millisecond precision. Empty text requires "
        "a metadata filter. Sorting accepts the contracted fields in either direction, places "
        "missing values last and breaks ties by document ID ascending. Pagination is one-based "
        "with an exact authorized total and a 10000-result window. Active documents and the "
        "required authorization allowlist are filtered in the engine before counting/pagination. "
        "The default lexical mode includes native snippets and plain-text highlights with "
        "Unicode code-point offsets (not UTF-16). Render fragments as text. Filter-only queries "
        "have a null snippet and empty highlights. Missing highlights do not remove valid hits. "
        "Explicit simple/title modes use literal partial matching with AND across terms; title "
        "searches titles only. Advanced mode requires a versioned, validated JSON ast and empty "
        "query. Public modes currently return no highlights. Inspect opt-in search_features on "
        "capabilities for supported limits and unavailable features; external stays unavailable. "
        "Empty allowlists return zero results without querying the engine. Requires search:read, "
        "which grants authority to supply document allowlists on behalf of Paperless. "
        "Only the trusted monolith component should receive this permission."
    ),
)
async def search_documents(
    query: SearchRequest,
    search: Annotated[SearchDocuments, Depends(get_search_documents)],
) -> SearchResponse:
    return await search(query)
