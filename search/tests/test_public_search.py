"""Contract boundaries independent of the engine and the Django public API."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from search_service.advanced import AdvancedQuery
from search_service.application.projections import (
    document_projection,
    logical_projection,
    payload_checksum,
)
from search_service.contracts import IndexDocumentRequest, SearchRequest
from search_service.infrastructure.opensearch.public_query import compile_ast

FIXTURE = json.loads((Path(__file__).parent / "fixtures/public_search.json").read_text("utf-8"))
LEAF = {"op": "term", "field": "title", "value": "contrato"}


def request_payload(root: dict[str, Any]) -> dict[str, Any]:
    return {
        "query": "",
        "mode": "advanced",
        "ast": {"version": 1, "root": root},
        "authorization_scope": {"allowed_document_ids": [1, 2, 3]},
    }


@pytest.mark.contract
@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda case: case["name"])
def test_reference_derived_vectors_have_valid_internal_requests(case: dict[str, Any]) -> None:
    payload = (
        request_payload(case["ast"]["root"])
        if case["mode"] == "advanced"
        else {
            "query": case["query"],
            "mode": case["mode"],
            "authorization_scope": {"allowed_document_ids": [1, 2, 3]},
        }
    )
    SearchRequest.model_validate(payload)


@pytest.mark.parametrize(
    "root",
    [
        {"op": "script", "field": "title", "value": "contrato"},
        {**LEAF, "field": "_id"},
        {**LEAF, "field": "title.sort"},
        {**LEAF, "field": "deleted"},
        {**LEAF, "field": "source_version"},
        {**LEAF, "field": "viewer_id"},
        {**LEAF, "field": "public_search.title"},
        {**LEAF, "field": "custom_fields.unknown"},
        {**LEAF, "boost": 99},
        {**LEAF, "value": True},
        {**LEAF, "value": 1.5},
        {**LEAF, "value": ""},
        {**LEAF, "value": "\ud800"},
        {**LEAF, "field": "asn", "value": "100"},
        {**LEAF, "field": "asn", "value": -1},
        {**LEAF, "field": "document_id", "value": 0},
        {"op": "AND", "children": []},
        {"op": "OR", "children": [LEAF]},
        {"op": "NOT", "children": [LEAF]},
        {"op": "phrase", "field": "asn", "value": "100"},
        {"op": "prefix", "field": "asn", "value": "100"},
        {"op": "prefix", "field": "title", "value": "ab*"},
        {"op": "fuzzy", "field": "title", "value": "word", "distance": 3},
        {"op": "fuzzy", "field": "title", "value": "two words"},
        {"op": "wildcard", "field": "title", "value": "*"},
        {"op": "wildcard", "field": "title", "value": "a*****"},
        {"op": "wildcard", "field": "title", "value": "202[0-1]*"},
        {"op": "wildcard", "field": "title", "value": "literal"},
        {"op": "wildcard", "field": "custom_fields.value", "value": "pol*"},
        {"op": "wildcard", "field": "title", "value": "a\\*"},
        {"op": "range", "field": "title", "gte": "a"},
        {"op": "range", "field": "custom_fields.value", "gte": 1},
        {"op": "range", "field": "asn"},
        {"op": "range", "field": "asn", "gte": 1, "gt": 2},
        {"op": "range", "field": "asn", "lte": 1, "lt": 2},
        {"op": "range", "field": "asn", "gt": 2, "lte": 2},
        {"op": "range", "field": "asn", "gte": 3, "lte": 2},
        {"op": "range", "field": "created", "gte": "today"},
        {"op": "range", "field": "created", "gte": "2026-02-30"},
        {"op": "range", "field": "modified", "gte": "2026-01-01"},
        {"op": "range", "field": "added", "gte": "2026-01-01T00:00:00"},
        {"op": "range", "field": "added", "gte": "now-1d"},
        {"op": "range", "field": "added", "gte": "0001-01-01T00:00:00+14:00"},
        {"op": "exists", "field": "notes.user"},
        {"op": "exists", "field": "custom_fields.name"},
    ],
)
def test_invalid_ast_never_reaches_any_engine_call(
    client: TestClient,
    opensearch_client: MagicMock,
    root: dict[str, Any],
) -> None:
    response = client.post(
        "/internal/v1/search",
        content=json.dumps(request_payload(root)),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    opensearch_client.search.assert_not_awaited()
    opensearch_client.indices.analyze.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "external"},
        {"mode": "simple"},
        {"mode": "lexical"},
        {"ast": None},
        {"query": "title:contrato"},
        {"ast": {"version": 2, "root": LEAF}},
        {"ast": {"version": True, "root": LEAF}},
        {"ast": {"version": 1.0, "root": LEAF}},
        {"ast": {"version": "1", "root": LEAF}},
        {"ast": {"version": 1, "root": LEAF, "query_string": "*:*"}},
    ],
)
def test_modes_and_versions_fail_closed(
    client: TestClient,
    opensearch_client: MagicMock,
    changes: dict[str, Any],
) -> None:
    response = client.post("/internal/v1/search", json={**request_payload(LEAF), **changes})
    assert response.status_code == 422
    opensearch_client.search.assert_not_awaited()
    opensearch_client.indices.analyze.assert_not_called()


def test_bounds_apply_before_recursive_parsing() -> None:
    root: dict[str, Any] = dict(LEAF)
    for _ in range(8):
        root = {"op": "NOT", "child": root}
    with pytest.raises(ValidationError, match="depth or node"):
        AdvancedQuery.model_validate({"version": 1, "root": root})
    root = {"op": "AND", "children": [LEAF] * 64}
    with pytest.raises(ValidationError, match="depth or node"):
        AdvancedQuery.model_validate({"version": 1, "root": root})
    root = {"op": "AND", "children": [{**LEAF, "value": "x" * 100}] * 3}
    with pytest.raises(ValidationError, match="complexity"):
        AdvancedQuery.model_validate({"version": 1, "root": root})


def test_folding_literals_cannot_introduce_extra_wildcard_operators() -> None:
    ast = AdvancedQuery.model_validate(
        {
            "version": 1,
            "root": {
                "op": "wildcard",
                "field": "checksum",
                "value": "literal＊star*",
            },
        }
    )
    assert compile_ast(ast.root, {"literal＊star": "literal*star"}) == {
        "wildcard": {
            "public_search.checksum": {
                "value": r"literal\*star*",
                "rewrite": "constant_score",
            }
        },
    }


def test_simple_term_budget_rejects_without_engine_calls(
    client: TestClient,
    opensearch_client: MagicMock,
) -> None:
    for mode in ("simple", "title"):
        response = client.post(
            "/internal/v1/search",
            json={
                "mode": mode,
                "query": "word " * 33,
                "authorization_scope": {"allowed_document_ids": [1]},
            },
        )
        assert response.status_code == 422
    opensearch_client.search.assert_not_awaited()
    opensearch_client.indices.analyze.assert_not_called()


def test_capabilities_are_opt_in_and_do_not_enable_external(client: TestClient) -> None:
    assert "search_features" not in client.get("/internal/v1/capabilities").json()
    features = client.get("/internal/v1/capabilities?include_search_features=true").json()[
        "search_features"
    ]
    assert features["modes"] == ["lexical", "simple", "title", "advanced"]
    assert features["ast_versions"] == [1]
    assert features["legacy_public_equivalence"] is features["external"] is False
    assert features["typed_custom_field_filters"] is features["relative_dates"] is True
    assert features["advanced_cjk"] is features["public_highlights"] is True


@pytest.mark.parametrize(
    "field,attribute",
    [
        ("public_search", "enabled"),
        ("public_metadata", "enabled"),
        ("public_search.asn", "index"),
        ("public_search.modified", "doc_values"),
        ("public_search.checksum", "index"),
        ("public_search.notes", "enabled"),
    ],
)
def test_capabilities_reject_disabled_public_projection_fields(
    client: TestClient,
    opensearch_client: MagicMock,
    field: str,
    attribute: str,
) -> None:
    properties = opensearch_client.indices.get.return_value["search-documents-v1"]["mappings"][
        "properties"
    ]
    target = properties
    for part in field.split(".")[:-1]:
        target = target[part]["properties"]
    target[field.split(".")[-1]][attribute] = False
    response = client.get("/internal/v1/capabilities?include_search_features=true")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "INDEX_INCOMPATIBLE"


def test_projection_extension_keeps_existing_checksum_vectors_and_explicit_defaults(
    document_payload: dict[str, Any],
) -> None:
    original = IndexDocumentRequest.model_validate(document_payload)
    omitted = original.model_copy(update={"public_metadata": None})
    assert original.model_dump(mode="json") == document_payload
    assert payload_checksum(1, original) == payload_checksum(1, omitted)
    extended = IndexDocumentRequest.model_validate({**document_payload, "public_metadata": {}})
    metadata = logical_projection(1, extended)["public_metadata"]
    assert metadata["notes"] == metadata["custom_fields"] == metadata["barcodes"] == []
    assert metadata["asn"] is metadata["added"] is None
    assert payload_checksum(1, original) != payload_checksum(1, extended)


def test_public_timestamp_offsets_preserve_replay_and_checksum(
    document_payload: dict[str, Any],
) -> None:
    a = IndexDocumentRequest.model_validate(
        {
            **document_payload,
            "public_metadata": {"added": "2026-11-17T12:00:00Z"},
        }
    )
    b = IndexDocumentRequest.model_validate(
        {
            **document_payload,
            "public_metadata": {"added": "2026-11-17T09:00:00-03:00"},
        }
    )
    assert payload_checksum(1, a) == payload_checksum(1, b)
    assert document_projection(1, a) == document_projection(1, b)


@pytest.mark.parametrize(
    "metadata",
    [
        {"unknown": "x"},
        {"asn": "1"},
        {"page_count": True},
        {"asn": -1},
        {"added": "now"},
        {"added": "0001-01-01T00:00:00+14:00"},
        {"notes": [{"note": "x", "unknown": "y"}]},
        {"custom_fields": [{"name": "x", "value": {"arbitrary": "object"}}]},
        {"tag": ["\ud800"]},
    ],
)
def test_public_projection_does_not_accept_dynamic_fields(
    document_payload: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        IndexDocumentRequest.model_validate({**document_payload, "public_metadata": metadata})
