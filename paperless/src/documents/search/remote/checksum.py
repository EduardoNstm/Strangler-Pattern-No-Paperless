"""SEARCH sha256-canonical-json-v1, independent of source/transport revisions."""

import json
from datetime import UTC
from hashlib import sha256

from documents.search.remote.schemas import DocumentPayload


def canonical_document_json(document_id: int, payload: DocumentPayload) -> str:
    source = payload.model_dump(mode="json", exclude={"source_version"})
    for field in ("created_at", "modified_at"):
        source[field] = (
            getattr(payload, field)
            .astimezone(UTC)
            .isoformat(
                timespec="microseconds",
            )
        )
    source["tag_ids"] = sorted(set(payload.tag_ids))
    if (
        payload.public_metadata is not None
        and payload.public_metadata.added is not None
    ):
        source["public_metadata"]["added"] = payload.public_metadata.added.astimezone(
            UTC,
        ).isoformat(timespec="microseconds")
    return json.dumps(
        {"document_id": document_id, **source},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def search_payload_hash(document_id: int, payload: DocumentPayload) -> str:
    return sha256(
        canonical_document_json(document_id, payload).encode("utf-8"),
    ).hexdigest()
