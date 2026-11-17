"""Complete, canonical source projections; the monolith remains the source of truth."""

from datetime import UTC
from typing import Any

from search_service.contracts import IndexDocumentRequest


def document_projection(document_id: int, document: IndexDocumentRequest) -> dict[str, Any]:
    source = document.model_dump(mode="json")
    # Equivalent RFC 3339 offsets compare as the same revision. Preserve OCR verbatim.
    source["created_at"] = document.created_at.astimezone(UTC).isoformat(timespec="microseconds")
    source["modified_at"] = document.modified_at.astimezone(UTC).isoformat(timespec="microseconds")
    return {"document_id": document_id, **source, "deleted": False}


def tombstone_projection(document_id: int, source_version: int) -> dict[str, Any]:
    return {"document_id": document_id, "source_version": source_version, "deleted": True}
