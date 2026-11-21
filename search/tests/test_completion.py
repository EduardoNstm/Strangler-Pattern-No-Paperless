import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from search_service.advanced import AdvancedQuery
from search_service.config import Settings
from search_service.contracts import (
    IndexDocumentRequest,
    SearchRequest,
    SuggestRequest,
    SuggestResponse,
)
from search_service.embeddings import Embeddings
from search_service.errors import InvalidSearchQuery
from search_service.infrastructure.opensearch.inventory import Inventory
from search_service.infrastructure.opensearch.query import build_metadata_filters
from search_service.infrastructure.opensearch.store import OpenSearchStore
from search_service.security import ServiceCredential
from search_service.typed_fields import CustomFieldFilter


@pytest.mark.contract
@pytest.mark.parametrize(
    "method,path",
    [
        ("post", "/internal/v1/suggest"),
        ("post", "/internal/v1/similar"),
        ("get", "/internal/v1/index/inventory"),
        ("post", "/internal/v1/index/rebuilds"),
        ("get", "/internal/v1/index/rebuilds/status"),
        ("post", "/internal/v1/index/rebuilds/recover"),
        ("put", "/internal/v1/index/rebuilds/test/documents"),
        ("post", "/internal/v1/index/rebuilds/test/verify"),
        ("post", "/internal/v1/index/rebuilds/test/activate"),
    ],
)
def test_new_operations_require_specific_permissions_before_body(
    client: TestClient,
    service_credentials: dict[str, ServiceCredential],
    opensearch_client: MagicMock,
    method: str,
    path: str,
) -> None:
    for identity in ("reader", "indexer", "deleter", "disabled"):
        response = client.request(
            method,
            path,
            content=b"{broken",
            headers={
                "Authorization": "Bearer " + service_credentials[identity].token.get_secret_value()
            },
        )
        assert response.status_code == 403
    opensearch_client.search.assert_not_awaited()


@pytest.mark.contract
@pytest.mark.parametrize(
    "changes",
    [
        {"query": "a"},
        {"query": "a" * 101},
        {"query": "  "},
        {"query": "\ud800x"},
        {"limit": 0},
        {"limit": 21},
        {"limit": True},
        {"authorization_scope": {}},
    ],
)
def test_suggest_validation(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SuggestRequest.model_validate(
            {"query": "ab", "authorization_scope": {"allowed_document_ids": [1]}, **changes}
        )
    with pytest.raises(ValidationError):
        SuggestResponse(suggestions=["a", "a"], index_generation="test")


@pytest.mark.parametrize(
    "kind,value",
    [
        ("integer", "10"),
        ("integer", True),
        ("integer", 1.5),
        ("boolean", "false"),
        ("number", float("inf")),
        ("number", True),
        ("date", "2026-02-30"),
    ],
)
def test_custom_types_cannot_be_coerced(kind: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        CustomFieldFilter.model_validate({"field_id": 1, "data_type": kind, "value": value})


def test_custom_field_filters_are_nested_and_typed() -> None:
    request = SearchRequest.model_validate(
        {
            "query": "",
            "authorization_scope": {"allowed_document_ids": [1]},
            "filters": {
                "custom_fields": [
                    {"field_id": 8, "data_type": "integer", "operator": "gt", "value": 9},
                    {"field_id": 9, "data_type": "boolean", "value": False},
                ]
            },
        }
    )
    clauses = build_metadata_filters(request.filters)
    assert clauses[0]["nested"]["query"]["bool"]["filter"] == [
        {"term": {"typed_custom_fields.field_id": 8}},
        {"range": {"typed_custom_fields.integer": {"gt": 9}}},
    ]
    assert clauses[1]["nested"]["query"]["bool"]["filter"][1] == {
        "term": {"typed_custom_fields.boolean": False}
    }


def test_relative_dates_are_resolved_with_explicit_clock_and_timezone() -> None:
    root = {
        "op": "range",
        "field": "modified",
        "gte": {"relative": "today"},
        "lt": {"relative": "tomorrow"},
    }
    with pytest.raises(ValidationError, match="reference_time"):
        AdvancedQuery.model_validate({"version": 1, "root": root})
    ast = AdvancedQuery.model_validate(
        {
            "version": 1,
            "root": root,
            "reference_time": "2026-03-08T12:00:00Z",
            "timezone": "America/New_York",
        }
    )
    assert ast.root.model_dump()["gte"] == "2026-03-08T05:00:00.000000+00:00"
    assert ast.root.model_dump()["lt"] == "2026-03-09T04:00:00.000000+00:00"
    assert isinstance(root["gte"], dict)  # No mutation of the producer's AST.
    with pytest.raises(ValidationError, match="timezone"):
        AdvancedQuery.model_validate(
            {
                "version": 1,
                "root": root,
                "reference_time": "2026-03-08T12:00:00Z",
                "timezone": "not/a/timezone",
            }
        )


def test_inventory_cursor_tampering_expiry_and_parameter_binding(
    opensearch_client: MagicMock,
) -> None:
    inventory = Inventory(OpenSearchStore(opensearch_client, Settings()))
    token = inventory.encode({"expires": 0, "generation": "old"})
    with pytest.raises(InvalidSearchQuery):
        inventory.decode(token)
    with pytest.raises(InvalidSearchQuery):
        inventory.decode(token + "a")


def test_model_cannot_fall_back_to_fake_vectors(tmp_path: Path) -> None:
    assert not Embeddings(None).ready
    with pytest.raises(Exception, match="unavailable"):
        asyncio.run(Embeddings(None).encode("test"))
    (tmp_path / "manifest.json").write_text(json.dumps({"model_id": "unapproved"}), "utf-8")
    with pytest.raises(ValueError, match="identity"):
        Embeddings(tmp_path).load()


def test_operational_metadata_does_not_change_logical_checksum(
    document_payload: dict[str, Any],
) -> None:
    from search_service.application.projections import payload_checksum

    document = IndexDocumentRequest.model_validate(document_payload)
    assert payload_checksum(1, document) == payload_checksum(
        1, document.model_copy(update={"source_version": document.source_version + 1})
    )


@pytest.mark.contract
def test_executable_completion_fixtures() -> None:
    import search_service.contracts as contracts

    fixtures = json.loads(
        (Path(__file__).parent / "fixtures/completion_contracts.json").read_text(encoding="utf-8")
    )
    for name, payload in fixtures.items():
        getattr(contracts, name).model_validate(payload)


def test_additional_observability_uses_only_bounded_operation_names() -> None:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from prometheus_client import generate_latest

    from search_service.telemetry import Telemetry

    exporter = InMemorySpanExporter()
    telemetry = Telemetry(Settings(environment="test"), exporter=exporter)
    telemetry.start()
    operations = (
        "search.suggest",
        "search.similar",
        "search.inventory",
        "search.vector.semantic",
        "search.vector.hybrid",
        "search.rebuild.prepare",
        "search.rebuild.backfill",
        "search.rebuild.verify",
        "search.rebuild.activate",
        "search.rebuild.recover",
    )
    for operation in operations:
        with telemetry.operation(operation):
            pass
    asyncio.run(telemetry.shutdown())
    spans = exporter.get_finished_spans()
    assert {span.name for span in spans} == set(operations)
    assert all(
        set(span.attributes or {}) <= {"operation.type", "operation.outcome"} for span in spans
    )
    assert telemetry.metrics is not None
    metrics = generate_latest(telemetry.metrics.registry).decode()
    assert all(f'operation="{op}",outcome="success"' in metrics for op in operations)


def test_same_revision_cannot_change_numeric_json_representation(
    document_payload: dict[str, Any],
) -> None:
    from unittest.mock import AsyncMock

    from search_service.application.documents import DocumentWriter
    from search_service.application.persistence import DocumentStore, StoredRevision
    from search_service.application.projections import document_projection, payload_checksum
    from search_service.errors import VersionConflict

    first = IndexDocumentRequest.model_validate(
        {
            **document_payload,
            "public_metadata": {
                "custom_fields": [
                    {"name": "Amount", "field_id": 1, "data_type": "number", "typed_value": 1}
                ]
            },
        }
    )
    payload = first.model_dump(mode="json")
    payload["public_metadata"]["custom_fields"][0]["typed_value"] = 1.0
    replay = IndexDocumentRequest.model_validate(payload)
    assert payload_checksum(1, first) != payload_checksum(1, replay)
    store = AsyncMock(spec=DocumentStore)
    store.get.return_value = StoredRevision(document_projection(1, first), 1, 1)
    with pytest.raises(VersionConflict):
        asyncio.run(DocumentWriter(store).index(1, replay))
    store.put.assert_not_awaited()
