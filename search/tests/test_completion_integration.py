"""Real persistent-backend acceptance of discovery, snapshots, cutover and vectors."""

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import AnyHttpUrl

from search_service.app import create_app
from search_service.config import Settings
from search_service.infrastructure.opensearch.client import create_client

pytestmark = pytest.mark.integration


@pytest.fixture
def completed_client(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    auth_headers: dict[str, str],
    opensearch_test_connection: dict[str, Any],
) -> Iterator[TestClient]:
    if not os.environ.get("OPENSEARCH_TEST_URL"):
        pytest.fail("Acceptance requires OPENSEARCH_TEST_URL; backend absence is not a pass.")
    monkeypatch.setattr("search_service.app.create_client", create_client)
    settings = Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index="test-completion-" + uuid4().hex,
        opensearch_conflict_retries=10,
        opensearch_max_retries=0,
        public_search_language=getattr(request, "param", "none"),
        embedding_model_path=Path(os.environ["EMBEDDING_TEST_MODEL_PATH"])
        if os.environ.get("EMBEDDING_TEST_MODEL_PATH")
        else None,
        **opensearch_test_connection,
    )
    try:
        with TestClient(create_app(settings), headers=auth_headers) as client:
            yield client
    finally:

        async def cleanup() -> None:
            connection = create_client(settings)
            try:
                assert settings.opensearch_index.startswith("test-completion-")
                await connection.indices.delete(
                    index=settings.opensearch_index + "*", params={"ignore": 404}
                )
            finally:
                await connection.close()

        asyncio.run(cleanup())


def put(client: TestClient, payload: dict[str, Any], identifier: int, **changes: Any) -> None:
    response = client.put(
        f"/internal/v1/index/documents/{identifier}",
        json={**payload, "source_version": 1, **changes},
    )
    assert response.status_code == 200, response.text


def test_substring_filters_scope_and_long_ocr(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    c = completed_client
    content = "AÇÃO literal *? between words " + "long OCR " * 10000 + "FIM"
    for identifier in (1, 2):
        put(c, document_payload, identifier, title="literal", content=content)
    for lookup, value in [
        ("icontains", "*? between words"),
        ("istartswith", "ação literal *?"),
        ("iendswith", "OCR FIM"),
    ]:
        response = c.post(
            "/internal/v1/search",
            json={
                "query": "",
                "filters": {"text": [{"fields": ["content"], "lookup": lookup, "value": value}]},
                "authorization_scope": {"allowed_document_ids": [1]},
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["pagination"]["total"] == 1
        assert [hit["document_id"] for hit in response.json()["results"]] == [1]


def test_known_schema_upgrade_preserves_revisions_tombstones_and_source(
    document_payload: dict[str, Any],
    opensearch_test_connection: dict[str, Any],
) -> None:
    from search_service.application.projections import (
        document_projection,
        payload_checksum,
        tombstone_projection,
    )
    from search_service.contracts import IndexDocumentRequest
    from search_service.infrastructure.opensearch.schema import index_definition
    from search_service.migrate import migrate

    if not os.environ.get("OPENSEARCH_TEST_URL"):
        pytest.fail("Migration acceptance requires OPENSEARCH_TEST_URL.")
    settings = Settings(
        environment="test",
        opensearch_url=AnyHttpUrl(os.environ["OPENSEARCH_TEST_URL"]),
        opensearch_index="test-migration-" + uuid4().hex,
        **opensearch_test_connection,
    )

    async def verify() -> None:
        connection = create_client(settings)
        try:
            definition = index_definition(settings.opensearch_index + "-active")
            definition["mappings"]["_meta"]["search_service_schema"] = 2
            del definition["mappings"]["properties"]["raw_search"]
            await connection.indices.create(index=settings.opensearch_index, body=definition)
            source = document_projection(1, IndexDocumentRequest.model_validate(document_payload))
            del source["raw_search"]
            for document in (source, tombstone_projection(2, 19)):
                await connection.index(
                    index=settings.opensearch_index,
                    id=document["document_id"],
                    body=document,
                    params={"refresh": "wait_for"},
                )
            assert (await migrate(settings, dry_run=True))["status"] == "upgrade_required"
            result = await migrate(settings)
            assert result["status"] == "upgraded"
            assert result["index_generation"] != result["source_generation"]
            aliases = await connection.indices.get_alias(name=settings.opensearch_index + "-active")
            target = next(iter(aliases))
            migrated = (await connection.get(index=target, id="1"))["_source"]
            assert migrated["source_version"] == document_payload["source_version"]
            assert migrated["raw_search"]["content"] == document_payload["content"].upper()
            assert migrated["payload_checksum"] == payload_checksum(
                1, IndexDocumentRequest.model_validate(document_payload)
            )
            assert (await connection.get(index=target, id="2"))["_source"]["source_version"] == 19
            assert (await connection.get(index=target, id="2"))["_source"]["deleted"]
            assert await connection.indices.exists(index=settings.opensearch_index)
            assert (await migrate(settings))["status"] == "current"
        finally:
            assert settings.opensearch_index.startswith("test-migration-")
            await connection.indices.delete(
                index=settings.opensearch_index + "*", params={"ignore": 404}
            )
            await connection.close()

    asyncio.run(verify())


def test_scoped_suggest_similar_and_revision_metadata(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    c = completed_client
    put(c, document_payload, 1, title="Eletricidade", content="energia conta pagamento cliente")
    put(c, document_payload, 2, title="Fatura", content="energia conta pagamento mensal")
    put(c, document_payload, 3, title="Segredo", content="energia conta pagamento secretissimo")
    scope = {"allowed_document_ids": [1, 2]}
    response = c.post("/internal/v1/suggest", json={"query": "se", "authorization_scope": scope})
    assert response.status_code == 200, response.text
    assert response.json()["suggestions"] == []
    response = c.post(
        "/internal/v1/suggest", json={"query": "en", "limit": 1, "authorization_scope": scope}
    )
    assert response.json()["suggestions"] == ["energia"]
    response = c.post("/internal/v1/similar", json={"document_id": 1, "authorization_scope": scope})
    assert response.status_code == 200, response.text
    result = response.json()
    assert [hit["document_id"] for hit in result["results"]] == [2]
    assert result["results"][0]["source_version"] == 1
    assert result["results"][0]["indexed_at"]
    assert result["index_generation"]
    hidden = [
        c.post(
            "/internal/v1/similar", json={"document_id": identifier, "authorization_scope": scope}
        ).json()
        for identifier in (3, 999)
    ]
    assert hidden[0] == hidden[1]


def test_inventory_snapshot_cursor_and_safe_rebuild_rollback(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    c = completed_client
    for identifier in range(1, 5):
        put(c, document_payload, identifier)
    assert c.delete("/internal/v1/index/documents/4?source_version=2").status_code == 204
    params: dict[str, Any] = {"page_size": 1, "include_deleted": True}
    first = c.get("/internal/v1/index/inventory", params=params)
    assert first.status_code == 200, first.text
    old = first.json()["index_generation"]
    cursor = first.json()["next_cursor"]
    assert cursor
    assert (
        c.get(
            "/internal/v1/index/inventory", params={**params, "cursor": cursor, "page_size": 2}
        ).status_code
        == 422
    )
    assert (
        c.get("/internal/v1/index/inventory", params={**params, "cursor": cursor + "a"}).status_code
        == 422
    )
    put(c, document_payload, 2, source_version=2, content="concurrent update")
    snapshot = c.get("/internal/v1/index/inventory", params={**params, "cursor": cursor}).json()
    assert snapshot["items"][0]["source_version"] == 1
    prepared = c.post(
        "/internal/v1/index/rebuilds",
        json={"expected_active_generation": old, "require_public_metadata": False},
    )
    assert prepared.status_code == 200, prepared.text
    candidate = prepared.json()["index_generation"]
    put(c, document_payload, 1, source_version=2, content="latest data")
    assert c.delete("/internal/v1/index/documents/3?source_version=2").status_code == 204
    verified = c.post(f"/internal/v1/index/rebuilds/{candidate}/verify")
    assert verified.status_code == 200, verified.text
    activated = c.post(
        f"/internal/v1/index/rebuilds/{candidate}/activate",
        json={
            "expected_active_generation": old,
            "manifest_checksum": verified.json()["manifest_checksum"],
        },
    )
    assert activated.status_code == 200, activated.text
    inventory = c.get("/internal/v1/index/inventory", params={"include_deleted": True}).json()
    assert inventory["index_generation"] == candidate
    assert [(i["document_id"], i["source_version"], i["deleted"]) for i in inventory["items"]] == [
        (1, 2, False),
        (2, 2, False),
        (3, 2, True),
        (4, 2, True),
    ]
    assert all(i["payload_checksum"] is None for i in inventory["items"] if i["deleted"])
    assert all(
        set(i) == {"document_id", "source_version", "deleted", "payload_checksum"}
        for i in inventory["items"]
    )
    # A live writer follows the new alias; the retained index is reconciled for rollback.
    put(c, document_payload, 1, source_version=3, content="after cutover")
    verified = c.post(f"/internal/v1/index/rebuilds/{old}/verify")
    assert verified.status_code == 200, verified.text
    rollback = c.post(
        f"/internal/v1/index/rebuilds/{old}/activate",
        json={
            "expected_active_generation": candidate,
            "manifest_checksum": verified.json()["manifest_checksum"],
        },
    )
    assert rollback.status_code == 200, rollback.text
    rows = c.get("/internal/v1/index/inventory").json()
    assert rows["index_generation"] == old and rows["items"][0]["source_version"] == 3


def test_typed_filters_and_public_safe_highlights(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    c = completed_client
    for identifier, number in ((1, 2), (2, 10)):
        put(
            c,
            document_payload,
            identifier,
            title="Café ação",
            content="Ação <script>untrusted</script> 😀 café",
            public_metadata={
                "custom_fields": [
                    {
                        "name": "Amount",
                        "value": str(number),
                        "field_id": 1,
                        "data_type": "integer",
                        "typed_value": number,
                    },
                    {"name": "Paid", "field_id": 2, "data_type": "boolean", "typed_value": False},
                ]
            },
        )
    scope = {"allowed_document_ids": [1, 2]}
    response = c.post(
        "/internal/v1/search",
        json={
            "query": "acao",
            "mode": "simple",
            "authorization_scope": scope,
            "filters": {
                "custom_fields": [
                    {"field_id": 1, "data_type": "integer", "operator": "gt", "value": 3}
                ]
            },
        },
    )
    assert response.status_code == 200, response.text
    assert [h["document_id"] for h in response.json()["results"]] == [2]
    for mode in ("simple", "title", "advanced"):
        payload: dict[str, Any] = {"query": "acao", "mode": mode, "authorization_scope": scope}
        if mode == "advanced":
            payload.update(
                query="",
                ast={"version": 1, "root": {"op": "term", "field": "content", "value": "acao"}},
            )
        response = c.post("/internal/v1/search", json=payload)
        assert response.status_code == 200, response.text
        for hit in response.json()["results"]:
            assert hit["highlights"]
            assert "<search-hit>" not in hit["snippet"]
            for highlight in hit["highlights"]:
                for span in highlight["spans"]:
                    assert highlight["fragment"][span["start"] : span["end"]].lower() == "ação"


def test_real_semantic_hybrid_authorization_and_vector_deletion(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    if not os.environ.get("EMBEDDING_TEST_MODEL_PATH"):
        pytest.fail("Semantic acceptance requires the pinned EMBEDDING_TEST_MODEL_PATH.")
    c = completed_client
    put(c, document_payload, 1, title="Invoice", content="The electricity bill is due for payment")
    put(c, document_payload, 2, title="Futebol", content="O campeonato termina com a partida final")
    put(c, document_payload, 3, title="energy expenses payment", content="energy expenses payment")
    put(c, document_payload, 4, title="Deleted", content="energy payment")
    assert c.delete("/internal/v1/index/documents/4?source_version=2").status_code == 204
    features = c.get("/internal/v1/capabilities?include_search_features=true").json()[
        "search_features"
    ]
    assert features["strategies"] == ["lexical", "semantic", "hybrid"]
    nearest = c.post(
        "/internal/v1/search",
        json={
            "query": "energy expenses payment",
            "strategy": "semantic",
            "authorization_scope": {"allowed_document_ids": [1, 2, 3]},
        },
    )
    assert nearest.status_code == 200, nearest.text
    assert nearest.json()["results"][0]["document_id"] == 3
    for strategy in ("semantic", "hybrid"):
        response = c.post(
            "/internal/v1/search",
            json={
                "query": "energy expenses payment",
                "strategy": strategy,
                "include_metadata": True,
                "authorization_scope": {"allowed_document_ids": [1, 2]},
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["results"][0]["document_id"] == 1
        assert {h["document_id"] for h in result["results"]} == {1, 2}
        assert result["pagination"]["total"] == 2
        assert result["index_generation"] and result["results"][0]["indexed_at"]
    assert c.delete("/internal/v1/index/documents/1?source_version=2").status_code == 204
    response = c.post(
        "/internal/v1/search",
        json={
            "query": "energy",
            "strategy": "semantic",
            "authorization_scope": {"allowed_document_ids": [1]},
        },
    )
    assert response.status_code == 200 and response.json()["results"] == []


def test_schema1_migration_requires_producer_metadata_backfill(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    from search_service.application.projections import logical_projection
    from search_service.contracts import IndexDocumentRequest
    from search_service.infrastructure.opensearch.schema import index_definition

    c = completed_client
    store = cast(FastAPI, c.app).state.document_store

    async def legacy() -> None:
        # Only this fixture's empty, uniquely owned index is replaced to model schema 1.
        assert store.index.startswith("test-completion-")
        await store.client.indices.delete(index=store.index)
        definition = index_definition(store.alias)
        definition["mappings"]["_meta"]["search_service_schema"] = 1
        for field in (
            "public_search",
            "public_metadata",
            "typed_custom_fields",
            "suggestions",
            "payload_checksum",
            "indexed_at",
            "embedding",
            "embedding_model",
        ):
            definition["mappings"]["properties"].pop(field)
        await store.client.indices.create(index=store.index, body=definition)
        doc = IndexDocumentRequest.model_validate({**document_payload, "source_version": 1})
        await store.client.index(
            index=store.index,
            id="1",
            body={**logical_projection(1, doc), "source_version": 1, "deleted": False},
            params={"refresh": "wait_for"},
        )

    assert c.portal is not None
    c.portal.call(legacy)
    assert c.get("/health/ready").status_code == 503
    old = c.get("/internal/v1/index/inventory").json()["index_generation"]
    prepared = c.post("/internal/v1/index/rebuilds", json={"expected_active_generation": old})
    assert prepared.status_code == 200, prepared.text
    candidate = prepared.json()["index_generation"]
    assert c.post(f"/internal/v1/index/rebuilds/{candidate}/verify").status_code == 409
    revision = {
        "document_id": 1,
        "source_version": 1,
        "document": {
            **document_payload,
            "source_version": 1,
            "public_metadata": {"correspondent": "Producer backfill", "tag": ["restored"]},
        },
    }
    backfill = c.put(f"/internal/v1/index/rebuilds/{candidate}/documents", json=revision)
    assert backfill.status_code == 204, backfill.text
    assert (
        c.put(f"/internal/v1/index/rebuilds/{candidate}/documents", json=revision).status_code
        == 204
    )
    verified = c.post(f"/internal/v1/index/rebuilds/{candidate}/verify")
    assert verified.status_code == 200, verified.text
    activated = c.post(
        f"/internal/v1/index/rebuilds/{candidate}/activate",
        json={
            "expected_active_generation": old,
            "manifest_checksum": verified.json()["manifest_checksum"],
        },
    )
    assert activated.status_code == 200, activated.text
    assert c.get("/health/ready").status_code == 200
    # The incompatible generation remains remotely inspectable and was never modified.
    assert (
        c.get("/internal/v1/index/inventory", params={"index_generation": old}).status_code == 200
    )


def test_rebuild_concurrent_upsert_delete_and_stale_manifest(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    from search_service.application.documents import DocumentWriter
    from search_service.contracts import (
        ActivateRebuildRequest,
        IndexDocumentRequest,
        PrepareRebuildRequest,
    )
    from search_service.errors import ApplicationError

    c = completed_client
    store = cast(FastAPI, c.app).state.document_store
    manager = cast(FastAPI, c.app).state.rebuild

    async def exercise() -> None:
        writer = DocumentWriter(store, conflict_retries=10)
        doc = IndexDocumentRequest.model_validate({**document_payload, "source_version": 1})
        await writer.index(1, doc)
        await writer.index(2, doc)
        generation = await store.get_generation()
        # Simultaneous live mutations and snapshot seeding are reconciled by verify/cutover.
        prepared, _, _ = await asyncio.gather(
            manager.prepare(
                PrepareRebuildRequest(
                    expected_active_generation=generation, require_public_metadata=False
                )
            ),
            writer.index(1, doc.model_copy(update={"source_version": 2})),
            writer.delete(2, 2),
        )
        verified = await manager.verify(prepared.index_generation)
        await writer.index(1, doc.model_copy(update={"source_version": 3}))
        with pytest.raises(ApplicationError, match="Reconcile"):
            await manager.activate(
                prepared.index_generation,
                ActivateRebuildRequest(
                    expected_active_generation=generation,
                    manifest_checksum=verified.manifest_checksum,
                ),
            )
        assert await store.is_ready()  # A rejected activation restores write availability.
        verified = await manager.verify(prepared.index_generation)
        await manager.activate(
            prepared.index_generation,
            ActivateRebuildRequest(
                expected_active_generation=generation, manifest_checksum=verified.manifest_checksum
            ),
        )
        current, deleted = await asyncio.gather(store.get(1), store.get(2))
        assert current.source["source_version"] == 3
        assert deleted.source["deleted"] and deleted.source["source_version"] == 2
        with pytest.raises(ApplicationError):
            await writer.index(2, doc)

    assert c.portal is not None
    c.portal.call(exercise)


@pytest.mark.parametrize("completed_client", ["English", "Portuguese"], indirect=True)
def test_configured_stemming_and_prefix_wildcard_alternatives(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    c = completed_client
    language = cast(FastAPI, c.app).state.settings.public_search_language
    text = "copies copyright payments" if language == "English" else "pagamentos serviços contratos"
    term = "payment" if language == "English" else "pagamento"
    prefix = "copy" if language == "English" else "serviços"
    put(c, document_payload, 1, title="Sample", content=text)
    for op, value in (("term", term), ("prefix", prefix), ("wildcard", term + "*")):
        response = c.post(
            "/internal/v1/search",
            json={
                "mode": "advanced",
                "query": "",
                "ast": {"version": 1, "root": {"op": op, "field": "content", "value": value}},
                "authorization_scope": {"allowed_document_ids": [1]},
            },
        )
        assert response.status_code == 200, response.text
        assert [h["document_id"] for h in response.json()["results"]] == [1], (op, language)
    assert (
        c.get("/internal/v1/capabilities?include_search_features=true").json()["search_features"][
            "stemming"
        ]
        is True
    )


def test_cjk_structure_metadata_and_unicode_phrase_regressions(
    completed_client: TestClient,
    document_payload: dict[str, Any],
) -> None:
    c = completed_client
    put(
        c,
        document_payload,
        1,
        title="東京の案内",
        content="東京都 invoice ação café",
        public_metadata={"correspondent": "東京都民"},
    )
    put(c, document_payload, 2, title="Latin", content="invoice cafe\u0301 ac\u0327a\u0303o")
    put(c, document_payload, 3, title="東京 only", content="東京都 unrelated")

    def search(root: dict[str, Any]) -> list[int]:
        result = c.post(
            "/internal/v1/search",
            json={
                "query": "",
                "mode": "advanced",
                "ast": {"version": 1, "root": root},
                "sort": {"field": "document_id", "direction": "asc"},
                "authorization_scope": {"allowed_document_ids": [1, 2, 3]},
            },
        )
        assert result.status_code == 200, result.text
        return [h["document_id"] for h in result.json()["results"]]

    cjk = {"op": "term", "field": "content", "value": "東京"}
    invoice = {"op": "term", "field": "content", "value": "invoice"}
    assert search(cjk) == [1, 3]
    assert search({"op": "AND", "children": [invoice, {"op": "NOT", "child": cjk}]}) == [2]
    assert search({"op": "term", "field": "correspondent", "value": "東京"}) == [1]
    assert search({"op": "phrase", "field": "content", "value": "東京 invoice"}) == [1]
    assert search({"op": "term", "field": "content", "value": "café"}) == [1, 2]
    assert search(
        {"op": "wildcard", "field": "content", "value": "invoi[c-e]*", "syntax": "glob-brackets-v1"}
    ) == [1, 2]
