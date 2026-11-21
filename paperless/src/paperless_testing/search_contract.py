"""Strict HTTP fake helpers backed by the pinned SEARCH export."""

import json
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator
from jsonschema import FormatChecker

from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.schemas import DocumentPayload

CONTRACT_PATH = (
    Path(__file__).resolve().parents[1]
    / "documents/tests/search/fixtures/search-producer-contract-1.0.json"
)
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
GENERATION = "search-test-physical-index-uuid"


def validate_put(payload):
    Draft202012Validator(
        CONTRACT["schemas"]["IndexDocumentRequest"],
        format_checker=FormatChecker(),
    ).validate(payload)


def completed_receipt(document_id, payload):
    if isinstance(payload, DocumentPayload):
        payload = json.loads(payload.model_dump_json())
    validate_put(payload)
    return {
        "document_id": document_id,
        "source_version": payload["source_version"],
        "status": "completed",
        "payload_checksum": search_payload_hash(
            document_id,
            DocumentPayload.model_validate_json(json.dumps(payload)),
        ),
        "index_generation": GENERATION,
    }


def completed_http_response(request):
    document_id = int(request.url.path.rsplit("/", 1)[1])
    if request.method == "DELETE":
        assert dict(request.url.params).keys() == {"source_version"}
        assert int(request.url.params["source_version"]) > 0
        assert request.content == b""
        return httpx.Response(204)
    assert request.method == "PUT"
    assert not request.url.params
    return httpx.Response(
        200,
        json=completed_receipt(document_id, json.loads(request.content)),
    )
