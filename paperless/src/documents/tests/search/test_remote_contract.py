"""Producer compatibility against an immutable export from the SEARCH checkout."""

import json
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from documents.search.remote.checksum import canonical_document_json
from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.schemas import CapabilitiesResponse
from documents.search.remote.schemas import DocumentPayload
from paperless.network import PinnedHostHTTPTransport
from paperless_testing.factories import DocumentFactory
from paperless_testing.search_contract import CONTRACT
from paperless_testing.search_contract import GENERATION
from paperless_testing.search_contract import completed_receipt
from paperless_testing.search_contract import validate_put

ARTIFACT_SHA256 = "ffdc81c46c0ac6feb1c42f74589c4b08476c914617579cea4946989aeeab1a07"


@pytest.fixture
def client(monkeypatch, httpx_mock):
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )
    with SearchClient(
        SearchServiceConfig(
            url="https://search.internal/",
            token="test-service-token",
            external_indexing_enabled=True,
        ),
    ) as client:
        yield client


@pytest.fixture
def payload():
    return DocumentPayload.model_validate_json(
        json.dumps(CONTRACT["checksum_vectors"][0]["payload"]),
    )


def capabilities():
    return {
        "contract_version": "1.0",
        "schema_version": 1,
        "index_generation": GENERATION,
        "checksum_algorithm": "sha256-canonical-json-v1",
        "capabilities": {
            "synchronous_indexing": True,
            "persistent_tombstones": True,
            "monotonic_source_versions": True,
            "idempotent_replay": True,
            "payload_checksum": True,
            "authorization_before_pagination": True,
        },
    }


def test_real_search_export_is_pinned():
    artifact = (
        Path(__file__).with_name("fixtures") / "search-producer-contract-1.0.json"
    )
    assert sha256(artifact.read_bytes()).hexdigest() == ARTIFACT_SHA256


@pytest.mark.parametrize("vector", CONTRACT["checksum_vectors"])
def test_checksum_matches_search_export(vector):
    payload = DocumentPayload.model_validate_json(json.dumps(vector["payload"]))
    validate_put(json.loads(payload.model_dump_json()))
    assert (
        canonical_document_json(vector["document_id"], payload)
        == vector["canonical_json"]
    )
    assert (
        search_payload_hash(vector["document_id"], payload)
        == vector["payload_checksum"]
    )
    equivalent = payload.model_copy(
        update={
            "source_version": payload.source_version + 50,
            "tag_ids": sorted(set(payload.tag_ids)),
            "created_at": payload.created_at.astimezone(UTC),
            "modified_at": payload.modified_at.astimezone(UTC),
        },
    )
    assert (
        search_payload_hash(vector["document_id"], equivalent)
        == vector["payload_checksum"]
    )
    assert (
        search_payload_hash(vector["document_id"] + 1, equivalent)
        != vector["payload_checksum"]
    )


@pytest.mark.django_db
@pytest.mark.parametrize("naive", [False, True])
def test_mapper_produces_search_contract_and_normalizes_dates(settings, naive):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.TIME_ZONE = "America/Fortaleza"
    modified = datetime.fromisoformat("2026-11-17T06:30:00.123456-03:00")
    document = DocumentFactory(created=datetime(2026, 6, 7, tzinfo=UTC).date())
    from documents.models import Document

    Document.objects.filter(pk=document.pk).update(
        modified=modified.replace(tzinfo=None) if naive else modified,
    )
    payload = document_to_search_payload(document, 29)
    validate_put(json.loads(payload.model_dump_json()))
    assert payload.created_at == datetime(2026, 6, 7, tzinfo=UTC)
    assert payload.modified_at.utcoffset() == timedelta(0)
    if not naive:
        assert payload.modified_at == modified
    assert payload.source_version == 29
    assert "document_id" not in payload.model_dump()


@pytest.mark.parametrize(
    "method,status",
    [("PUT", 201), ("PUT", 202), ("PUT", 204), ("DELETE", 200), ("DELETE", 202)],
)
def test_uncontracted_success_is_rejected(client, payload, httpx_mock, method, status):
    httpx_mock.add_response(status_code=status, json=completed_receipt(51, payload))
    with pytest.raises(SearchResponseError):
        if method == "PUT":
            client.upsert_document(51, payload)
        else:
            client.delete_document(51, source_version=payload.source_version)


@pytest.mark.parametrize(
    "field,value",
    [
        ("document_id", 52),
        ("document_id", True),
        ("source_version", 6),
        ("source_version", "7"),
        ("status", "accepted"),
        ("payload_checksum", "0" * 64),
        ("payload_checksum", "A" * 64),
        ("index_generation", ""),
        ("index_generation", "a" * 129),
        ("index_generation", None),
        ("version", 7),
    ],
)
def test_divergent_receipt_is_rejected(client, payload, httpx_mock, field, value):
    receipt = completed_receipt(51, payload)
    receipt[field] = value
    httpx_mock.add_response(json=receipt)
    with pytest.raises(SearchResponseError):
        client.upsert_document(51, payload)


@pytest.mark.parametrize(
    "field",
    ["document_id", "source_version", "status", "payload_checksum", "index_generation"],
)
def test_incomplete_receipt_is_rejected(client, payload, httpx_mock, field):
    receipt = completed_receipt(51, payload)
    del receipt[field]
    httpx_mock.add_response(json=receipt)
    with pytest.raises(SearchResponseError):
        client.upsert_document(51, payload)


def test_reads_real_capabilities_and_binds_generation(client, payload, httpx_mock):
    Draft202012Validator(CONTRACT["schemas"]["CapabilitiesResponse"]).validate(
        capabilities(),
    )
    httpx_mock.add_response(json=capabilities())
    metadata = client.get_capabilities()
    assert metadata == CapabilitiesResponse.model_validate(capabilities())
    assert httpx_mock.get_requests()[0].url.path == "/internal/v1/capabilities"
    httpx_mock.add_response(json=completed_receipt(51, payload))
    result = client.upsert_document(51, payload)
    Draft202012Validator(CONTRACT["schemas"]["IndexDocumentResponse"]).validate(
        result.model_dump(exclude={"status_code", "request_id"}),
    )
    assert result.index_generation == metadata.index_generation
    assert result.payload_checksum == search_payload_hash(51, payload)
    changed = completed_receipt(51, payload)
    changed["index_generation"] = "different-physical-index"
    httpx_mock.add_response(json=changed)
    with pytest.raises(SearchResponseError):
        client.upsert_document(51, payload)


def test_explicit_generation_must_match_receipt(client, payload, httpx_mock):
    client.config = replace(client.config, index_generation="expected-physical-index")
    httpx_mock.add_response(json=completed_receipt(51, payload))
    with pytest.raises(SearchResponseError):
        client.upsert_document(51, payload)


@pytest.mark.parametrize(
    "feature",
    [
        "synchronous_indexing",
        "persistent_tombstones",
        "monotonic_source_versions",
        "idempotent_replay",
        "payload_checksum",
    ],
)
def test_advertised_incompatible_indexing_sends_no_write(
    client,
    payload,
    httpx_mock,
    feature,
):
    metadata = capabilities()
    metadata["capabilities"][feature] = False
    httpx_mock.add_response(json=metadata)
    client.get_capabilities()
    with pytest.raises(SearchContractError):
        client.upsert_document(51, payload)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("contract_version", "2.0"),
        ("schema_version", 0),
        ("checksum_algorithm", "sha256"),
        ("index_generation", ""),
        ("capabilities", {}),
    ],
)
def test_invalid_capabilities_are_rejected(client, httpx_mock, field, value):
    httpx_mock.add_response(json={**capabilities(), field: value})
    with pytest.raises(SearchResponseError):
        client.get_capabilities()


@pytest.mark.parametrize(
    "field,value",
    [
        ("document_id", 51),
        ("version", 7),
        ("correspondent_id", "name"),
        ("owner_id", True),
        ("source_version", 2**63),
        ("title", " "),
        ("content", "\ud800"),
    ],
)
def test_old_or_invalid_payload_is_rejected(payload, field, value):
    with pytest.raises(ValidationError):
        DocumentPayload.model_validate({**payload.model_dump(), field: value})


@pytest.mark.parametrize("document_id", [0, True, 2**63, "51"])
def test_invalid_path_id_sends_nothing(client, payload, httpx_mock, document_id):
    with pytest.raises(SearchContractError):
        client.upsert_document(document_id, payload)
    assert not httpx_mock.get_requests()
