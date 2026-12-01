import json
from pathlib import Path
from typing import Any

import pytest

from search_service.application.projections import (
    canonical_document_json,
    logical_projection,
    payload_checksum,
)
from search_service.contracts import IndexDocumentRequest

pytestmark = pytest.mark.contract
FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "payload_checksums.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("vector", FIXTURES["vectors"], ids=lambda vector: vector["name"])
def test_checksum_interoperability_vectors(vector: dict[str, Any]) -> None:
    for request in [vector["request"], *vector["equivalent_requests"]]:
        document = IndexDocumentRequest.model_validate(request)
        identity = vector["document_id"]
        assert logical_projection(identity, document) == vector["logical_projection"]
        assert canonical_document_json(identity, document) == vector["canonical_json"]
        assert payload_checksum(identity, document) == vector["payload_checksum"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("title", "changed"),
        ("content", "changed"),
        ("created_at", "2026-11-17T12:00:00.000001Z"),
        ("modified_at", "2026-11-17T12:05:00.000001Z"),
        ("correspondent_id", None),
        ("document_type_id", None),
        ("tag_ids", [1, 4]),
        ("owner_id", None),
    ],
)
def test_each_logical_field_changes_checksum(field: str, value: Any) -> None:
    vector = FIXTURES["vectors"][0]
    document = IndexDocumentRequest.model_validate({**vector["request"], field: value})
    assert payload_checksum(vector["document_id"], document) != vector["payload_checksum"]


def test_identity_is_logical_but_revision_is_operational() -> None:
    vector = FIXTURES["vectors"][0]
    document = IndexDocumentRequest.model_validate(vector["request"])
    assert payload_checksum(124, document) != vector["payload_checksum"]
    assert (
        payload_checksum(123, document.model_copy(update={"source_version": 16}))
        == (vector["payload_checksum"])
    )
