from typing import Protocol

from search_service.application.persistence import ConcurrentWrite, DocumentStore
from search_service.application.projections import document_projection, tombstone_projection
from search_service.contracts import (
    Identifier,
    IndexDocumentRequest,
    IndexDocumentResponse,
    SearchRequest,
    SearchResponse,
    SourceVersion,
)
from search_service.errors import OperationNotSupported, SearchUnavailable, VersionConflict


class DocumentWriter:
    def __init__(self, store: DocumentStore, *, conflict_retries: int = 3) -> None:
        self.store = store
        self.conflict_retries = conflict_retries

    async def index(
        self, document_id: Identifier, document: IndexDocumentRequest
    ) -> IndexDocumentResponse:
        await self._write(document_id, document, document.source_version)
        return IndexDocumentResponse(document_id=document_id, status="accepted")

    async def delete(self, document_id: Identifier, source_version: SourceVersion) -> None:
        await self._write(document_id, None, source_version)

    async def _write(
        self, document_id: int, document: IndexDocumentRequest | None, source_version: int
    ) -> None:
        source = (
            document_projection(document_id, document)
            if document is not None
            else tombstone_projection(document_id, source_version)
        )
        for attempt in range(self.conflict_retries + 1):
            current = await self.store.get(document_id)
            if current is not None:
                if source_version < current.source["source_version"]:
                    raise VersionConflict()
                if source_version == current.source["source_version"]:
                    if current.source != source:
                        raise VersionConflict()
                    # Still CAS-write an identical replay: an earlier timed-out write may not
                    # have refreshed yet. This also checks races with a concurrent newer write.
            try:
                await self.store.put(source, expected=current)
                return
            except ConcurrentWrite:
                if attempt == self.conflict_retries:
                    raise VersionConflict() from None


class IndexDocument(Protocol):
    async def __call__(
        self, document_id: Identifier, document: IndexDocumentRequest
    ) -> IndexDocumentResponse: ...


class DeleteDocument(Protocol):
    async def __call__(self, document_id: Identifier, source_version: SourceVersion) -> None: ...


class SearchDocuments(Protocol):
    async def __call__(self, query: SearchRequest) -> SearchResponse: ...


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
