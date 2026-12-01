"""Export SEARCH DTOs and checksum vectors without writing to its checkout.

Run with Paperless's Python: scripts/export_search_producer_contract.py ../search
Review changes and update the pinned artifact digest in test_remote_contract.py.
"""

# ruff: noqa: INP001, T201

import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
source = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(source / "src"))

from search_service import contracts  # noqa: E402
from search_service.application.projections import canonical_document_json  # noqa: E402
from search_service.application.projections import payload_checksum  # noqa: E402

examples = [
    {
        "title": "Relatório 東京 😀",
        "content": ' OCR\n\t"quoted" \\ / café e\u0301 \u0000 ',
        "created_at": "2026-06-07T00:00:00Z",
        "modified_at": "2026-11-17T06:30:00.123456-03:00",
        "correspondent_id": 17,
        "document_type_id": 23,
        "tag_ids": [9, 2, 9],
        "owner_id": 42,
        "source_version": 7,
    },
    {
        "title": "Empty OCR",
        "content": "",
        "created_at": "2026-01-01T01:00:00+01:00",
        "modified_at": "2026-01-01T00:00:00Z",
        "correspondent_id": None,
        "document_type_id": None,
        "tag_ids": [],
        "owner_id": None,
        "source_version": 9223372036854775807,
    },
]
artifact = {
    "contract_version": contracts.CONTRACT_VERSION,
    "checksum_algorithm": contracts.CHECKSUM_ALGORITHM,
    "source_sha256": {
        name: hashlib.sha256(
            (source / "src/search_service" / name).read_bytes(),
        ).hexdigest()
        for name in (
            "contracts.py",
            "application/projections.py",
            "http/documents.py",
            "http/capabilities.py",
            "advanced.py",
            "typed_fields.py",
            "http/operations.py",
        )
    },
    "schemas": {
        model.__name__: model.model_json_schema()
        for model in (
            contracts.IndexDocumentRequest,
            contracts.IndexDocumentResponse,
            contracts.CapabilitiesResponse,
            contracts.SearchRequest,
            contracts.SuggestRequest,
            contracts.SuggestResponse,
            contracts.SimilarRequest,
            contracts.InventoryResponse,
            contracts.BackfillRevision,
            contracts.RebuildResponse,
        )
    },
    "checksum_vectors": [],
}
for vector in json.loads(
    (source / "tests/fixtures/payload_checksums.json").read_text(encoding="utf-8"),
)["vectors"]:
    example = vector["request"]
    index = vector["document_id"]
    payload = contracts.IndexDocumentRequest.model_validate_json(json.dumps(example))
    canonical = canonical_document_json(index, payload)
    checksum = payload_checksum(index, payload)
    assert canonical == vector["canonical_json"]
    assert checksum == vector["payload_checksum"]
    artifact["checksum_vectors"].append(
        {
            "document_id": index,
            "payload": example,
            "canonical_json": canonical,
            "payload_checksum": checksum,
        },
    )

destination = (
    Path(__file__).resolve().parents[1]
    / "src/documents/tests/search/fixtures/search-producer-contract-1.0.json"
)
destination.parent.mkdir(parents=True, exist_ok=True)
destination.write_text(
    json.dumps(artifact, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
    newline="\n",
)
print(hashlib.sha256(destination.read_bytes()).hexdigest())
