from typing import Protocol

from search_service.contracts import (
    Identifier,
    IndexDocumentRequest,
    IndexDocumentResponse,
    SearchRequest,
    SearchResponse,
    SourceVersion,
)
from search_service.errors import OperationNotSupported, SearchUnavailable


class IndexDocument(Protocol):
    async def __call__(
        self, document_id: Identifier, document: IndexDocumentRequest
    ) -> IndexDocumentResponse:
        ...


class DeleteDocument(Protocol):
    async def __call__(self, document_id: Identifier, source_version: SourceVersion) -> None:
        ...


class SearchDocuments(Protocol):
    async def __call__(self, query: SearchRequest) -> SearchResponse:
        ...


async def index_document_unavailable(
    document_id: Identifier, document: IndexDocumentRequest
) -> IndexDocumentResponse:
    raise OperationNotSupported("Document indexing is not implemented.")


async def delete_document_unavailable(
    document_id: Identifier, source_version: SourceVersion
) -> None:
    raise OperationNotSupported("Document deletion is not implemented.")


async def search_documents_unavailable(query: SearchRequest) -> SearchResponse:
    raise SearchUnavailable()
