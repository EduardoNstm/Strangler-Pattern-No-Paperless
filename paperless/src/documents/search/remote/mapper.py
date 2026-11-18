"""Map the logical Paperless document to the existing HTTP contract."""

from documents.models import Document
from documents.search.remote.schemas import DocumentPayload
from documents.versioning import annotate_effective_content


def get_search_document(document_id: int) -> Document | None:
    return (
        annotate_effective_content(
            Document.objects.filter(pk=document_id, root_document__isnull=True),
        )
        .defer("content")
        .select_related("correspondent", "document_type")
        .prefetch_related("tags")
        .first()
    )


def document_to_search_payload(document: Document, version: int) -> DocumentPayload:
    if document.root_document_id is not None:
        document = Document.objects.get(pk=document.root_document_id)
    return DocumentPayload(
        document_id=document.pk,
        version=version,
        title=document.title,
        content=document.get_effective_content() or "",
        created=document.created,
        modified=document.modified,
        correspondent=document.correspondent.name if document.correspondent else None,
        document_type=document.document_type.name if document.document_type else None,
        tags=sorted(tag.name for tag in document.tags.all()),
    )
