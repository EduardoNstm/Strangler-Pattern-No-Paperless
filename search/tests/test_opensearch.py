import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from opensearchpy import (
    ConflictError,
    ConnectionError,
    ConnectionTimeout,
    NotFoundError,
    RequestError,
    TransportError,
)

from search_service.app import create_app
from search_service.application.persistence import ConcurrentWrite, StoredRevision
from search_service.config import Settings
from search_service.errors import (
    IndexIncompatible,
    IndexMissing,
    IndexWriteFailed,
    SearchUnavailable,
)
from search_service.infrastructure.opensearch.client import create_client
from search_service.infrastructure.opensearch.schema import index_definition
from search_service.infrastructure.opensearch.store import OpenSearchStore

INDEX = "search-documents-v1"
ALIAS = f"{INDEX}-active"


def test_client_uses_configured_timeout_auth_tls_and_bounded_retries() -> None:
    settings = Settings(
        opensearch_username="test-user",
        opensearch_password="private-value",
        opensearch_timeout_seconds=4,
        opensearch_max_retries=1,
    )
    with patch("search_service.infrastructure.opensearch.client.AsyncOpenSearch") as factory:
        create_client(settings)
    assert factory.call_args.kwargs["http_auth"] == ("test-user", "private-value")
    assert factory.call_args.kwargs["verify_certs"] is True
    assert factory.call_args.kwargs["timeout"] == 4
    assert factory.call_args.kwargs["max_retries"] == 1
    assert factory.call_args.kwargs["retry_on_timeout"] is True
    assert factory.call_args.kwargs["retry_on_status"] == (429, 502, 503, 504)
    assert "private-value" not in repr(settings)
    assert "test-user" not in repr(settings)


def test_missing_index_is_created_once(opensearch_client: MagicMock) -> None:
    metadata = opensearch_client.indices.get.return_value
    opensearch_client.indices.get.side_effect = [
        NotFoundError(404, "index_not_found_exception"),
        metadata,
    ]
    store = OpenSearchStore(opensearch_client, Settings())

    async def exercise() -> None:
        await store.initialize()
        await store.initialize()

    asyncio.run(exercise())
    opensearch_client.indices.create.assert_awaited_once_with(
        index=INDEX, body=index_definition(ALIAS)
    )
    assert store.initialized


def test_existing_index_is_preserved(opensearch_client: MagicMock) -> None:
    asyncio.run(OpenSearchStore(opensearch_client, Settings()).initialize())
    opensearch_client.indices.create.assert_not_awaited()
    opensearch_client.indices.delete.assert_not_called()


def test_mapping_validation_accepts_omitted_opensearch_defaults(
    opensearch_client: MagicMock,
) -> None:
    properties = opensearch_client.indices.get.return_value[INDEX]["mappings"]["properties"]
    for field in [*properties.values(), properties["title"]["fields"]["sort"]]:
        field.pop("index", None)
        field.pop("doc_values", None)
    asyncio.run(OpenSearchStore(opensearch_client, Settings()).initialize())


def test_concurrent_index_creation_validates_winner(opensearch_client: MagicMock) -> None:
    metadata = opensearch_client.indices.get.return_value
    opensearch_client.indices.get.side_effect = [
        NotFoundError(404, "index_not_found_exception"),
        metadata,
    ]
    opensearch_client.indices.create.side_effect = RequestError(
        400, "resource_already_exists_exception"
    )
    store = OpenSearchStore(opensearch_client, Settings())
    asyncio.run(store.initialize())
    assert store.initialized


@pytest.mark.parametrize(
    "change",
    [
        "version",
        "field_type",
        "analyzer",
        "not_indexed",
        "no_doc_values",
        "source_disabled",
        "source_excluded",
        "durability",
        "refresh",
        "alias",
        "analysis",
    ],
)
def test_incompatible_schema_never_deletes_data(opensearch_client: MagicMock, change: str) -> None:
    metadata = opensearch_client.indices.get.return_value[INDEX]
    mappings = metadata["mappings"]
    if change == "version":
        mappings["_meta"]["search_service_schema"] = 99
    elif change == "field_type":
        mappings["properties"]["tag_ids"]["type"] = "text"
    elif change == "analyzer":
        mappings["properties"]["content"]["analyzer"] = "standard"
    elif change == "not_indexed":
        mappings["properties"]["content"]["index"] = False
    elif change == "no_doc_values":
        mappings["properties"]["created_at"]["doc_values"] = False
    elif change == "source_disabled":
        mappings["_source"] = {"enabled": False}
    elif change == "source_excluded":
        mappings["_source"] = {"excludes": ["content"]}
    elif change == "durability":
        metadata["settings"]["index"]["translog"]["durability"] = "async"
    elif change == "refresh":
        metadata["settings"]["index"]["refresh_interval"] = "-1"
    elif change == "alias":
        metadata["aliases"][ALIAS] = {}
    else:
        metadata["settings"]["index"]["analysis"] = {}
    with pytest.raises(IndexIncompatible):
        asyncio.run(OpenSearchStore(opensearch_client, Settings()).initialize())
    opensearch_client.indices.create.assert_not_awaited()
    opensearch_client.indices.delete.assert_not_called()


def test_alias_cannot_span_other_indexes(opensearch_client: MagicMock) -> None:
    opensearch_client.indices.get_alias.return_value["another-index"] = {}
    with pytest.raises(IndexIncompatible):
        asyncio.run(OpenSearchStore(opensearch_client, Settings()).initialize())


@pytest.mark.parametrize("acknowledged", [False, None])
def test_unconfirmed_creation_is_unavailable(
    opensearch_client: MagicMock, acknowledged: bool | None
) -> None:
    opensearch_client.indices.get.side_effect = NotFoundError(404, "index_not_found_exception")
    opensearch_client.indices.create.return_value = {"acknowledged": acknowledged}
    with pytest.raises(SearchUnavailable):
        asyncio.run(OpenSearchStore(opensearch_client, Settings()).initialize())


def test_document_not_found_differs_from_index_not_found(opensearch_client: MagicMock) -> None:
    store = OpenSearchStore(opensearch_client, Settings())
    opensearch_client.get.side_effect = NotFoundError(404, "Not Found", {"found": False})
    assert asyncio.run(store.get(123)) is None
    opensearch_client.get.side_effect = NotFoundError(404, "index_not_found_exception")
    with pytest.raises(IndexMissing):
        asyncio.run(store.get(123))
    opensearch_client.get.side_effect = NotFoundError(404, "security_exception", None)
    with pytest.raises(SearchUnavailable):
        asyncio.run(store.get(123))


def test_get_retains_concurrency_tokens(opensearch_client: MagicMock) -> None:
    opensearch_client.get.side_effect = None
    opensearch_client.get.return_value = {
        "_source": {"document_id": 123, "source_version": 15},
        "_seq_no": 5,
        "_primary_term": 2,
    }
    result = asyncio.run(OpenSearchStore(opensearch_client, Settings()).get(123))
    assert result == StoredRevision({"document_id": 123, "source_version": 15}, 5, 2, INDEX)


@pytest.mark.parametrize("exists", [False, True])
def test_writes_use_stable_id_full_source_and_atomic_preconditions(
    opensearch_client: MagicMock, exists: bool
) -> None:
    store = OpenSearchStore(opensearch_client, Settings())
    source = {"document_id": 123, "source_version": 16, "deleted": True}
    expected = StoredRevision({"source_version": 15}, 7, 2) if exists else None
    asyncio.run(store.put(source, expected=expected))
    params = {
        "refresh": "wait_for",
        "timeout": "10000ms",
        "request_timeout": 10.0,
        **({"if_seq_no": 7, "if_primary_term": 2} if exists else {"op_type": "create"}),
    }
    written = opensearch_client.index.call_args.kwargs["body"]
    assert written["indexed_at"]
    assert {k: v for k, v in written.items() if k != "indexed_at"} == source
    opensearch_client.index.assert_awaited_once_with(
        index=INDEX, id="123", body=written, params=params
    )


def test_backend_version_conflict_requests_a_reload(opensearch_client: MagicMock) -> None:
    opensearch_client.index.side_effect = ConflictError(409, "version_conflict_engine_exception")
    with pytest.raises(ConcurrentWrite):
        asyncio.run(
            OpenSearchStore(opensearch_client, Settings()).put(
                {"document_id": 123, "source_version": 1, "deleted": True}, expected=None
            )
        )


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ConnectionError("N/A", "private-value"), SearchUnavailable),
        (ConnectionTimeout("TIMEOUT", "private-value"), SearchUnavailable),
        (TransportError(429, "es_rejected_execution_exception"), SearchUnavailable),
        (TransportError(503, "unavailable_shards_exception"), SearchUnavailable),
        (RequestError(400, "mapper_parsing_exception"), IndexWriteFailed),
        (NotFoundError(404, "index_not_found_exception"), IndexMissing),
    ],
)
def test_write_failures_are_controlled(
    opensearch_client: MagicMock, failure: TransportError, expected: type[Exception]
) -> None:
    opensearch_client.index.side_effect = failure
    with pytest.raises(expected, match="^(?!.*private-value)"):
        asyncio.run(
            OpenSearchStore(opensearch_client, Settings()).put(
                {"document_id": 123, "source_version": 1, "deleted": True}, expected=None
            )
        )


@pytest.mark.parametrize(
    "response",
    [{}, {"result": "noop"}, {"result": "updated", "_shards": {"successful": 0, "failed": 1}}],
)
def test_unconfirmed_write_is_never_success(
    opensearch_client: MagicMock, response: dict[str, Any]
) -> None:
    opensearch_client.index.return_value = response
    with pytest.raises(IndexWriteFailed):
        asyncio.run(
            OpenSearchStore(opensearch_client, Settings()).put(
                {"document_id": 123, "source_version": 1, "deleted": True}, expected=None
            )
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"_index": "wrong-generation"},
        {"_id": "456"},
        {"_shards": None},
        {"_shards": {"successful": 1}},
        {"_shards": {"successful": True, "failed": False}},
        {"_shards": {"successful": 1, "failed": 1}},
    ],
)
def test_incomplete_or_wrong_write_receipt_is_not_a_confirmation(
    opensearch_client: MagicMock, changes: dict[str, Any]
) -> None:
    opensearch_client.index.return_value.update(changes)
    with pytest.raises(IndexWriteFailed):
        asyncio.run(
            OpenSearchStore(opensearch_client, Settings()).put(
                {"document_id": 123, "source_version": 1, "deleted": True}, expected=None
            )
        )


@pytest.mark.parametrize("change_at", ["before_write", "after_write"])
def test_index_recreation_invalidates_confirmation_and_readiness(
    opensearch_client: MagicMock, change_at: str
) -> None:
    async def exercise() -> None:
        store = OpenSearchStore(opensearch_client, Settings())
        await store.initialize()

        def replace_generation() -> None:
            opensearch_client.indices.get.return_value[INDEX]["settings"]["index"]["uuid"] = (
                "replacement-generation"
            )

        if change_at == "before_write":
            replace_generation()
        else:

            async def index(**kwargs: Any) -> dict[str, Any]:
                replace_generation()
                return dict(opensearch_client.index.return_value)

            opensearch_client.index.side_effect = index
        with pytest.raises(IndexIncompatible):
            await store.put(
                {"document_id": 123, "source_version": 1, "deleted": True}, expected=None
            )
        assert not await store.is_ready()
        with pytest.raises(IndexIncompatible):
            await store.get_generation()

    asyncio.run(exercise())
    if change_at == "before_write":
        opensearch_client.index.assert_not_awaited()


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_http_waits_for_real_backend_confirmation(
    opensearch_client: MagicMock,
    document_payload: dict[str, Any],
    auth_headers: dict[str, str],
    method: str,
) -> None:
    import httpx

    async def exercise() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        opensearch_client.get.side_effect = NotFoundError(404, "Not Found", {"found": False})

        async def persist(**kwargs: Any) -> dict[str, Any]:
            entered.set()
            await release.wait()
            return dict(opensearch_client.index.return_value)

        opensearch_client.index.side_effect = persist
        transport = httpx.ASGITransport(app=create_app(Settings(environment="test")))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", headers=auth_headers
        ) as client:
            task = asyncio.create_task(
                client.request(
                    method,
                    "/internal/v1/index/documents/123",
                    json=document_payload if method == "PUT" else None,
                    params={"source_version": 16} if method == "DELETE" else None,
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=2)
            assert not task.done()
            release.set()
            response = await asyncio.wait_for(task, timeout=2)
            assert response.status_code == (200 if method == "PUT" else 204)

    asyncio.run(exercise())


@pytest.mark.parametrize("stage", ["startup", "write", "read"])
def test_http_backend_failures_are_safe_503_and_liveness_survives(
    opensearch_client: MagicMock,
    document_payload: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    stage: str,
    auth_headers: dict[str, str],
) -> None:
    failure = ConnectionTimeout("TIMEOUT", "password=private-value")
    opensearch_client.get.side_effect = NotFoundError(404, "Not Found", {"found": False})
    if stage == "startup":
        opensearch_client.indices.get.side_effect = failure
    elif stage == "read":
        opensearch_client.get.side_effect = failure
    else:
        opensearch_client.index.side_effect = failure
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.put("/internal/v1/index/documents/123", json=document_payload)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SEARCH_UNAVAILABLE"
        assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]
        assert "private-value" not in response.text + caplog.text
        assert client.get("/health/live").status_code == 200
        if stage == "startup":
            assert client.get("/health/ready").status_code == 503
    opensearch_client.close.assert_awaited_once()


def test_http_real_use_cases_confirm_writes_and_return_conflicts(
    opensearch_client: MagicMock, document_payload: dict[str, Any], auth_headers: dict[str, str]
) -> None:
    opensearch_client.get.side_effect = NotFoundError(404, "Not Found", {"found": False})
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        assert (
            client.put("/internal/v1/index/documents/123", json=document_payload).status_code == 200
        )
        assert (
            client.delete("/internal/v1/index/documents/123?source_version=16").status_code == 204
        )
        opensearch_client.get.side_effect = None
        opensearch_client.get.return_value = {
            "_source": {"source_version": 16, "deleted": True},
            "_seq_no": 2,
            "_primary_term": 1,
        }
        response = client.put("/internal/v1/index/documents/123", json=document_payload)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "VERSION_CONFLICT"


@pytest.mark.parametrize("kind", ["schema", "missing", "write"])
def test_http_controlled_infrastructure_error_codes(
    opensearch_client: MagicMock,
    document_payload: dict[str, Any],
    kind: str,
    auth_headers: dict[str, str],
) -> None:
    opensearch_client.get.side_effect = NotFoundError(404, "Not Found", {"found": False})
    if kind == "schema":
        opensearch_client.indices.get.return_value[INDEX]["mappings"]["dynamic"] = "true"
        code = "INDEX_INCOMPATIBLE"
    elif kind == "missing":
        opensearch_client.get.side_effect = NotFoundError(404, "index_not_found_exception")
        code = "INDEX_MISSING"
    else:
        opensearch_client.index.side_effect = RequestError(400, "mapper_parsing_exception")
        code = "INDEX_WRITE_FAILED"
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        response = client.put("/internal/v1/index/documents/123", json=document_payload)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == code
        assert client.get("/health/live").status_code == 200


def test_readiness_recovers_after_transient_backend_failure(
    opensearch_client: MagicMock, auth_headers: dict[str, str]
) -> None:
    failure = ConnectionError("N/A", "connection failed")
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        metadata = opensearch_client.indices.get.return_value
        opensearch_client.indices.get.side_effect = failure
        assert client.get("/health/ready").status_code == 503
        opensearch_client.indices.get.side_effect = None
        opensearch_client.indices.get.return_value = metadata
        assert client.get("/health/ready").status_code == 200


@pytest.mark.parametrize("status", ["green", "yellow", "red"])
def test_readiness_checks_index_primaries_without_mutation(
    opensearch_client: MagicMock, status: str
) -> None:
    opensearch_client.cluster.health.return_value["status"] = status
    assert asyncio.run(OpenSearchStore(opensearch_client, Settings()).is_ready()) == (
        status != "red"
    )
    opensearch_client.indices.create.assert_not_awaited()
    opensearch_client.index.assert_not_awaited()


@pytest.mark.parametrize("blocked", ["index", "cluster", "incompatible", "missing"])
def test_readiness_rejects_missing_incompatible_and_blocked_indexes(
    opensearch_client: MagicMock, blocked: str
) -> None:
    if blocked == "index":
        opensearch_client.indices.get.return_value[INDEX]["settings"]["index"]["blocks"] = {
            "write": "true"
        }
    elif blocked == "cluster":
        opensearch_client.cluster.state.return_value = {"blocks": {"global": {"6": {}}}}
    elif blocked == "incompatible":
        opensearch_client.indices.get.return_value[INDEX]["mappings"]["dynamic"] = "true"
    else:
        opensearch_client.indices.get.side_effect = NotFoundError(404, "index_not_found_exception")
    assert not asyncio.run(OpenSearchStore(opensearch_client, Settings()).is_ready())
    opensearch_client.indices.create.assert_not_awaited()


def test_readiness_timeout_is_bounded(opensearch_client: MagicMock) -> None:
    async def slow_get(**kwargs: Any) -> None:
        await asyncio.Event().wait()

    opensearch_client.indices.get.side_effect = slow_get
    store = OpenSearchStore(opensearch_client, Settings(readiness_timeout_seconds=0.01))
    assert not asyncio.run(store.is_ready())


def test_client_is_reused_and_closed_after_requests(
    opensearch_client: MagicMock, auth_headers: dict[str, str]
) -> None:
    with TestClient(create_app(Settings(environment="test")), headers=auth_headers) as client:
        for _ in range(3):
            assert client.get("/health/ready").status_code == 200
        opensearch_client.close.assert_not_awaited()
    opensearch_client.close.assert_awaited_once()
