from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Path, Query, Request, Response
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


def parse_http_integer(value: object) -> object:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return value


HttpIdentifier = Annotated[Identifier, BeforeValidator(parse_http_integer)]
HttpSourceVersion = Annotated[SourceVersion, BeforeValidator(parse_http_integer)]

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    405: {"model": ErrorResponse, "description": "METHOD_NOT_ALLOWED. See the Allow header."},
    422: {
        "model": ErrorResponse,
        "description": (
            "INVALID_PAYLOAD for malformed JSON or a missing/non-object body, INVALID_PARAMETER "
            "for invalid path/query parameters, or VALIDATION_ERROR for DTO validation failures."
        ),
    },
    500: {
        "model": ErrorResponse,
        "description": "CONTRACT_VALIDATION_ERROR for invalid use-case output, or INTERNAL_ERROR.",
    },
    501: {"model": ErrorResponse, "description": "OPERATION_NOT_SUPPORTED. Use case unavailable."},
    503: {"model": ErrorResponse, "description": "SEARCH_UNAVAILABLE. Search service unavailable."},
}

router = APIRouter(prefix="/internal/v1", tags=["internal"], responses=ERROR_RESPONSES)


def get_index_document(request: Request) -> IndexDocument:
    return cast(IndexDocument, request.app.state.index_document)


def get_delete_document(request: Request) -> DeleteDocument:
    return cast(DeleteDocument, request.app.state.delete_document)


def get_search_documents(request: Request) -> SearchDocuments:
    return cast(SearchDocuments, request.app.state.search_documents)


@router.put(
    "/index/documents/{document_id}",
    operation_id="index_document",
    status_code=202,
    response_model=IndexDocumentResponse,
    summary="Upsert a complete document revision",
    description=(
        "Internal service contract for both creation and updates. A 202 response means the "
        "application accepted the command for processing. The default implementation returns "
        "501 until SEARCH-03 provides the use case."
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
    description=(
        "Internal service contract. Supply source_version in the query string, using the same "
        "monotonic revision sequence as upserts. Repeating a deletion must be idempotent. A 204 "
        "response means synchronous deletion completed. The default implementation returns 501."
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
    description=(
        "Internal service contract. Metadata date bounds are inclusive. The authorization scope "
        "is a representation only. Trusted-origin verification and permission enforcement belong "
        "to SEARCH-07 and SEARCH-05. The default implementation returns 503 until a real search "
        "use case is available."
    ),
)
async def search_documents(
    query: SearchRequest,
    search: Annotated[SearchDocuments, Depends(get_search_documents)],
) -> SearchResponse:
    return await search(query)
