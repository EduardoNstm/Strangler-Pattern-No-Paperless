"""Complete, canonical source projections; the monolith remains the source of truth."""

import hashlib
import json
from datetime import UTC
from typing import Any

from search_service.contracts import IndexDocumentRequest
from search_service.dates import timestamp_microseconds
from search_service.text import nfc, public_words_text, simple_chunks


def logical_projection(document_id: int, document: IndexDocumentRequest) -> dict[str, Any]:
    """Checksum v1 projection, independent of revision and engine/transport metadata."""
    source = document.model_dump(mode="json", exclude={"source_version"})
    # Equivalent RFC 3339 offsets compare as the same revision. Preserve OCR verbatim.
    source["created_at"] = document.created_at.astimezone(UTC).isoformat(timespec="microseconds")
    source["modified_at"] = document.modified_at.astimezone(UTC).isoformat(timespec="microseconds")
    source["tag_ids"] = sorted(set(document.tag_ids))
    if document.public_metadata is not None and document.public_metadata.added is not None:
        source["public_metadata"]["added"] = document.public_metadata.added.astimezone(
            UTC
        ).isoformat(timespec="microseconds")
    return {"document_id": document_id, **source}


def canonical_document_json(document_id: int, document: IndexDocumentRequest) -> str:
    return json.dumps(
        logical_projection(document_id, document),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def payload_checksum(document_id: int, document: IndexDocumentRequest) -> str:
    canonical = canonical_document_json(document_id, document).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def document_projection(document_id: int, document: IndexDocumentRequest) -> dict[str, Any]:
    return {
        **logical_projection(document_id, document),
        "source_version": document.source_version,
        "deleted": False,
        "public_search": public_projection(document),
        "raw_search": {
            "title": document.title.upper(),
            "content": document.content.upper(),
            "correspondent": (
                document.public_metadata.correspondent or ""
                if document.public_metadata is not None
                else ""
            ).upper(),
        },
        "typed_custom_fields": [
            {"field_id": item.field_id, item.data_type: item.typed_value}
            for item in (document.public_metadata.custom_fields if document.public_metadata else [])
            if item.data_type is not None and item.typed_value is not None
        ],
        "suggestions": suggestion_values(document),
    }


def suggestion_values(document: IndexDocumentRequest) -> list[str]:
    import re

    values = [document.title, document.content]
    if document.public_metadata:
        m = document.public_metadata
        values.extend([m.correspondent or "", m.document_type or "", *m.tag])
    # A per-document keyword array, aggregated only after the authorization filter.
    return sorted(
        {
            nfc(v).lower()
            for text in values
            for v in re.findall(r"[^\W_]+", text)
            if 2 <= len(v) <= 128
        }
    )[:10000]


def public_projection(document: IndexDocumentRequest) -> dict[str, Any]:
    def normalize(value: Any) -> Any:
        if isinstance(value, str):
            return public_words_text(value)
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, dict):
            return {
                key: (item if key == "checksum" else normalize(item)) for key, item in value.items()
            }
        return value

    metadata = (
        normalize(document.public_metadata.model_dump(mode="json"))
        if (document.public_metadata is not None)
        else {}
    )
    metadata.pop("storage_path_id", None)
    if document.public_metadata is not None and document.public_metadata.added is not None:
        metadata["added"] = timestamp_microseconds(document.public_metadata.added)
    metadata["custom_fields"] = [
        {"name": item["name"], "value": item["value"]}
        for item in metadata.get("custom_fields", [])
        if item["value"] is not None
    ]
    return {
        **metadata,
        **{
            f"cjk_{field}": (
                [nfc(v) for v in document.public_metadata.tag]
                if field == "tag"
                else nfc(getattr(document.public_metadata, field) or "")
            )
            for field in ("correspondent", "document_type", "tag")
            if document.public_metadata is not None
        },
        "title": public_words_text(document.title),
        "content": public_words_text(document.content),
        "simple_title": simple_chunks(document.title),
        "simple_content": simple_chunks(document.content),
        "cjk_title": nfc(document.title),
        "cjk_content": nfc(document.content),
        "created": document.created_at.astimezone(UTC).date().isoformat(),
        "modified": timestamp_microseconds(document.modified_at),
        "num_notes": len(metadata.get("notes", [])),
    }


def tombstone_projection(document_id: int, source_version: int) -> dict[str, Any]:
    return {"document_id": document_id, "source_version": source_version, "deleted": True}
