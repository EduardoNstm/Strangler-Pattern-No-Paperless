"""PAPERLESS-08 routing, bounded shadow, activation and rollback safety."""

import json
import logging
from datetime import date
from io import StringIO
from unittest import mock
from uuid import uuid4

import httpx
import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from documents.models import Document
from documents.models import SearchLegacyIndexState
from documents.models import SearchSyncRun
from documents.models import SearchSyncState
from documents.search import get_backend
from documents.search import reset_backend
from documents.search.cutover import cutover_report
from documents.search.cutover import ensure_external_ready
from documents.search.cutover import ensure_legacy_ready
from documents.search.legacy import mark_legacy_stale
from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.documents import ExternalSearchAPIError
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchAuthorizationError
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchHit
from documents.search.remote.schemas import SearchQuery
from documents.search.remote.schemas import SearchResponse
from documents.search.remote.schemas import SearchResultPagination
from documents.search.remote.sync import schedule_document_search_sync
from documents.search.remote.tasks import sync_document_to_search
from documents.search.routing import SearchRoutingService
from documents.search.routing import SearchSnapshot
from documents.search.routing import compare_results
from documents.search.routing import correlation_id
from documents.search.routing import search_mode
from documents.search.routing import uses_external_search
from documents.views import DocumentSelectionMixin
from paperless.network import PinnedHostHTTPTransport
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global
from paperless_testing.permissions import grant_object

pytestmark = pytest.mark.django_db
QUERY = "created:[2026-01-01 TO 2026-12-31]"


@pytest.fixture(autouse=True)
def configuration(settings, paperless_dirs):
    settings.SEARCH_MODE = "legacy"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = True
    settings.SEARCH_SHADOW_COMPARISON_ENABLED = True
    settings.SEARCH_SHADOW_SAMPLE_RATE = 1.0
    settings.SEARCH_SERVICE_URL = "https://search.internal/"
    settings.SEARCH_SERVICE_TOKEN = "test-service-token"


@pytest.fixture
def user():
    user = UserFactory()
    grant_global(user, "view_document", "add_savedview", "view_savedview")
    return user


@pytest.fixture
def api(rest_api_client, user):
    rest_api_client.force_authenticate(user)
    rest_api_client.credentials(HTTP_ACCEPT="application/json; version=10")
    return rest_api_client


@pytest.fixture
def documents(user):
    rows = DocumentFactory.create_batch(
        5,
        owner=user,
        title="invoice",
        content="sensitive OCR bank payment",
        created=date(2026, 5, 1),
    )
    backend = get_backend()
    for document in rows:
        backend.add_or_update(document)
    return rows


@pytest.fixture
def remote():
    def respond(query, *, scope, request_id=None):
        ids = sorted(scope.allowed_document_ids, reverse=query.sort.direction == "desc")
        offset = (query.pagination.page - 1) * query.pagination.page_size
        return SearchResponse(
            results=[
                SearchHit(document_id=pk, snippet="private snippet")
                for pk in ids[offset : offset + query.pagination.page_size]
            ],
            pagination=SearchResultPagination(
                **query.pagination.model_dump(),
                total=len(ids),
            ),
        )

    with mock.patch(
        "documents.search.remote.client.SearchClient.search_documents",
        side_effect=respond,
    ) as client:
        yield client


@pytest.fixture
def approved_cutover(monkeypatch):
    # Current remote capabilities intentionally block production activation.
    # This fixture isolates external query behavior under verified prerequisites.
    monkeypatch.setattr("documents.search.cutover.ensure_external_ready", lambda: None)


@pytest.mark.parametrize("mode", ["legacy", "shadow", "external"])
def test_explicit_modes(settings, mode):
    settings.SEARCH_MODE = mode
    assert search_mode() == mode
    assert uses_external_search() == (mode == "external")


@pytest.mark.parametrize("invalid", ["", "EXTERNAL", "remote", True, 1])
def test_invalid_modes_rejected(settings, invalid):
    settings.SEARCH_MODE = invalid
    with pytest.raises(ImproperlyConfigured):
        search_mode()


@pytest.mark.parametrize("enabled,expected", [(False, "legacy"), (True, "external")])
def test_existing_flag_is_alias(settings, enabled, expected):
    settings.SEARCH_MODE = None
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = enabled
    assert search_mode() == expected


@pytest.mark.parametrize("mode", ["legacy", "shadow"])
def test_conflicting_alias_rejected(settings, mode):
    settings.SEARCH_MODE = mode
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = True
    with pytest.raises(ImproperlyConfigured):
        search_mode()


@pytest.mark.parametrize("relevance,key", [(False, "order"), (True, "relevance_order")])
def test_comparator_order(relevance, key):
    assert compare_results(
        SearchSnapshot(3, (1, 2)),
        SearchSnapshot(3, (2, 1)),
        relevance=relevance,
    ) == {key: 1}


def test_comparator_counts_membership_and_pagination():
    assert compare_results(
        SearchSnapshot(4, (1, 2), 1, 2),
        SearchSnapshot(5, (2, 3), 2, 3),
    ) == {
        "total": 1,
        "legacy_only": 1,
        "external_only": 1,
        "pagination": 1,
    }


def test_comparator_match_is_page_only():
    assert (
        compare_results(SearchSnapshot(500, (1, 2)), SearchSnapshot(500, (1, 2))) == {}
    )
    assert "1234567" not in repr(SearchSnapshot(1, (1234567,)))


@pytest.mark.parametrize("mode", ["legacy", "shadow"])
def test_public_legacy_and_shadow(api, documents, remote, settings, mode, caplog):
    baseline = api.get(
        "/api/documents/",
        {"query": QUERY, "ordering": "id", "page": 2, "page_size": 2},
    )
    settings.SEARCH_MODE = mode
    with caplog.at_level(logging.INFO, logger="paperless.search.remote"):
        response = api.get(
            "/api/documents/",
            {"query": QUERY, "ordering": "id", "page": 2, "page_size": 2},
        )
    assert response.status_code == 200
    assert response.data == baseline.data
    assert response.data["count"] == 5
    assert remote.call_count == (mode == "shadow")
    if mode == "shadow":
        record = next(
            record for record in caplog.records if hasattr(record, "comparison_extent")
        )
        assert record.divergence_count == 0
        assert record.comparison_extent == "page_and_reported_total"


def test_legacy_search_needs_no_remote_configuration(api, documents, remote, settings):
    settings.SEARCH_SERVICE_URL = settings.SEARCH_SERVICE_TOKEN = ""
    remote.side_effect = SearchConnectionError("unavailable")
    assert api.get("/api/documents/", {"text": "bank"}).status_code == 200
    remote.assert_not_called()


@pytest.mark.parametrize(
    "setting,value",
    [("SEARCH_SHADOW_COMPARISON_ENABLED", False), ("SEARCH_SHADOW_SAMPLE_RATE", 0.0)],
)
def test_shadow_can_be_disabled(api, documents, remote, settings, setting, value):
    settings.SEARCH_MODE = "shadow"
    setattr(settings, setting, value)
    assert api.get("/api/documents/", {"query": QUERY}).status_code == 200
    remote.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        SearchTimeoutError,
        SearchAuthenticationError,
        SearchAuthorizationError,
        SearchConnectionError,
        SearchUnavailableError,
        SearchResponseError,
        SearchScopeViolationError,
    ],
)
def test_shadow_failure_preserves_legacy_and_safe_logs(
    api,
    documents,
    remote,
    settings,
    caplog,
    error,
):
    baseline = api.get("/api/documents/", {"query": QUERY, "ordering": "id"})
    settings.SEARCH_MODE = "shadow"
    remote.side_effect = error(
        "sensitive OCR bank payment private snippet test-service-token",
    )
    request_id = str(uuid4())
    with caplog.at_level(logging.INFO, logger="paperless.search.remote"):
        response = api.get(
            "/api/documents/",
            {"query": QUERY, "ordering": "id"},
            HTTP_X_REQUEST_ID=request_id,
        )
    assert response.data == baseline.data
    assert remote.call_count == 1
    assert remote.call_args.kwargs["request_id"] == request_id
    record = next(
        record for record in caplog.records if hasattr(record, "comparison_extent")
    )
    assert record.request_id == request_id
    assert record.external_status == "error"
    assert record.category == (
        "security_constraints" if error == SearchScopeViolationError else "execution"
    )
    for secret in (QUERY, "sensitive OCR", "private snippet", "test-service-token"):
        assert secret not in caplog.text
        assert secret not in repr(record.__dict__)


@pytest.mark.parametrize(
    "params",
    [
        {"text": "bank"},
        {"query": "title:invoice"},
        {"content__icontains": "bank"},
        {"query": QUERY, "page": "last"},
    ],
)
def test_unsupported_shadow_never_compares_different_queries(
    api,
    documents,
    remote,
    settings,
    caplog,
    params,
):
    settings.SEARCH_MODE = "shadow"
    with caplog.at_level(logging.INFO, logger="paperless.search.remote"):
        response = api.get("/api/documents/", params)
    assert response.status_code == 200
    if "text" in params or params.get("query") == "title:invoice":
        remote.assert_called_once()
        expected_status = "ok"
    else:
        remote.assert_not_called()
        expected_status = "unsupported"
    assert any(
        getattr(record, "external_status", None) == expected_status
        for record in caplog.records
    )


def test_nested_consumers_do_not_compare_twice(settings):
    settings.SEARCH_MODE = "shadow"
    comparison = mock.Mock(
        return_value=(SearchSnapshot(0, ()), SearchSnapshot(0, ()), False),
    )
    router = SearchRoutingService()

    def inner():
        return router.execute(
            consumer="inner",
            legacy=lambda: "legacy",
            external=lambda: "external",
            shadow=comparison,
        )

    assert (
        router.execute(
            consumer="outer",
            legacy=inner,
            external=lambda: "external",
            shadow=comparison,
        )
        == "legacy"
    )
    comparison.assert_called_once()


def test_shadow_scope_includes_only_current_permitted_roots(
    api,
    documents,
    remote,
    settings,
    user,
):
    private = DocumentFactory(owner=UserFactory(), created=date(2026, 5, 1))
    shared = DocumentFactory(owner=UserFactory(), created=date(2026, 5, 1))
    grant_object(user, shared, "view_document")
    version = DocumentFactory(
        owner=user,
        root_document=documents[0],
        version_index=1,
        created=date(2026, 5, 1),
    )
    deleted = DocumentFactory(owner=user, created=date(2026, 5, 1))
    Document.global_objects.filter(pk=deleted.pk).update(deleted_at=timezone.now())
    outside = DocumentFactory(owner=user, created=date(2025, 5, 1))
    settings.SEARCH_MODE = "shadow"
    assert (
        api.get(
            "/api/documents/",
            {"query": QUERY, "allowed_document_ids": str(private.pk)},
        ).status_code
        == 200
    )
    scope = set(remote.call_args.kwargs["scope"].allowed_document_ids)
    assert scope == {*(doc.pk for doc in documents), shared.pk}
    assert scope.isdisjoint({private.pk, version.pk, deleted.pk, outside.pk})


def test_forbidden_shadow_results_are_security_divergences(
    api,
    documents,
    remote,
    settings,
    caplog,
):
    forbidden = DocumentFactory(owner=UserFactory())

    def respond(query, *, scope, request_id=None):
        return SearchResponse(
            results=[SearchHit(document_id=forbidden.pk, snippet="secret")],
            pagination=SearchResultPagination(**query.pagination.model_dump(), total=1),
        )

    remote.side_effect = respond
    settings.SEARCH_MODE = "shadow"
    with caplog.at_level(logging.INFO, logger="paperless.search.remote"):
        response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == 200
    assert forbidden.pk not in [row["id"] for row in response.data["results"]]
    assert any(
        getattr(record, "category", None) == "security_constraints"
        for record in caplog.records
    )


@pytest.mark.parametrize("mode", ["legacy", "shadow", "external"])
def test_selection_all_modes(user, documents, remote, settings, mode, approved_cutover):
    settings.SEARCH_MODE = mode
    ids = DocumentSelectionMixin()._resolve_document_ids(
        user=user,
        validated_data={
            "all": True,
            "filters": {"query": QUERY},
            "excluded_documents": [documents[0].pk],
        },
    )
    assert set(ids) == {doc.pk for doc in documents[1:]}
    assert remote.call_count == (mode != "legacy")
    if mode != "legacy":
        assert set(remote.call_args.kwargs["scope"].allowed_document_ids) == set(ids)


def test_selection_shadow_compares_only_one_page(user, documents, remote, settings):
    rows = DocumentFactory.create_batch(101, owner=user, created=date(2026, 5, 1))
    with get_backend().batch_update() as batch:
        batch.add_or_update_ids([row.pk for row in rows])
    settings.SEARCH_MODE = "shadow"
    ids = DocumentSelectionMixin()._resolve_document_ids(
        user=user,
        validated_data={"all": True, "filters": {"query": QUERY}},
    )
    assert len(ids) == 106
    remote.assert_called_once()
    assert remote.call_args.args[0].pagination.page_size == 100


def test_secondary_shadow_consumers_execute_bounded_authorized_comparisons(
    api,
    documents,
    remote,
    settings,
    caplog,
):
    settings.SEARCH_MODE = "shadow"
    from documents.search.remote.wire import SuggestResponse

    with (
        caplog.at_level(logging.INFO, logger="paperless.search.remote"),
        mock.patch(
            "documents.search.remote.client.SearchClient.suggest",
            return_value=SuggestResponse(
                suggestions=["bank"], index_generation="test-generation",
            ),
        ) as suggestions,
    ):
        assert api.get("/api/search/", {"query": "bank"}).status_code == 200
        assert api.get("/api/search/autocomplete/", {"term": "ban"}).status_code == 200
    remote.assert_called_once()
    suggestions.assert_called_once()
    consumers = {getattr(record, "consumer", None) for record in caplog.records}
    assert {"global_documents", "autocomplete"}.issubset(consumers)


@pytest.mark.parametrize("mode", ["legacy", "shadow", "external"])
def test_saved_view_preserves_rules_and_pagination(
    api,
    documents,
    remote,
    settings,
    mode,
    approved_cutover,
):
    created = api.post(
        "/api/saved_views/",
        {
            "name": "Invoices",
            "filter_rules": [{"rule_type": 20, "value": QUERY}],
            "page_size": 2,
            "sort_field": "id",
        },
        format="json",
    )
    assert created.status_code == 201
    settings.SEARCH_MODE = mode
    response = api.get(
        "/api/documents/",
        {
            "query": created.data["filter_rules"][0]["value"],
            "page_size": 2,
            "page": 2,
            "ordering": "id",
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 5
    assert [row["id"] for row in response.data["results"]] == [
        documents[2].pk,
        documents[3].pk,
    ]
    assert (
        api.get(f"/api/saved_views/{created.data['id']}/").data["filter_rules"]
        == created.data["filter_rules"]
    )


@pytest.mark.parametrize(
    "error,status",
    [
        (None, 200),
        (SearchTimeoutError, 504),
        (SearchAuthenticationError, 502),
        (SearchAuthorizationError, 502),
        (SearchConnectionError, 503),
    ],
)
def test_external_has_no_legacy_fallback(
    api,
    documents,
    remote,
    settings,
    approved_cutover,
    error,
    status,
):
    settings.SEARCH_MODE = "external"
    if error:
        remote.side_effect = error("private failure")
    with mock.patch(
        "documents.search.get_backend",
        side_effect=AssertionError("Tantivy read"),
    ):
        response = api.get("/api/documents/", {"query": QUERY, "ordering": "id"})
    assert response.status_code == status
    if status == 200:
        assert response.data["count"] == 5
    remote.assert_called_once()


@mock.patch(
    "documents.search.cutover.SearchClient.get_capabilities",
    side_effect=SearchConnectionError("unreachable"),
)
def test_external_activation_blocked_even_with_empty_local_backlog(
    _capabilities,
    api,
    documents,
    remote,
    settings,
):
    settings.SEARCH_MODE = "external"
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    for document in documents:
        SearchSyncState.objects.create(
            document_id=document.pk,
            payload_hash="hash",
            source_version=1,
            last_synced_version=1,
        )
    for operation in SearchSyncRun.Operation.values:
        SearchSyncRun.objects.create(
            operation=operation,
            status=SearchSyncRun.Status.COMPLETED,
        )
    report = cutover_report("external")
    assert report["checks"]["active_without_sync"] == 0
    assert report["checks"]["pending_revisions"] == 0
    assert not report["ready"]
    assert "remote_probe_failed" in report["blockers"]
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == 503
    remote.assert_not_called()


@mock.patch(
    "documents.search.cutover.SearchClient.get_capabilities",
    side_effect=SearchConnectionError("unreachable"),
)
def test_cutover_reports_pending_deletes_failures_and_missing_backfill(
    _capabilities,
    settings,
    documents,
):
    SearchSyncState.objects.create(
        document_id=documents[0].pk,
        desired_operation="DELETE",
        payload_hash="",
        last_error="SearchAuthenticationError",
    )
    SearchSyncRun.objects.create(
        operation="reconcile",
        status="failed",
        inconsistencies=1,
    )
    report = cutover_report("external")
    assert {"active_without_sync", "pending_delivery", "remote_probe_failed"}.issubset(
        report["blockers"],
    )
    with pytest.raises(ExternalSearchAPIError):
        ensure_external_ready()


@mock.patch(
    "documents.search.cutover.SearchClient.get_capabilities",
    side_effect=SearchConnectionError("unreachable"),
)
def test_cutover_command_reports_json_without_changing_documents(
    _capabilities,
    documents,
):
    before = list(Document.objects.values())
    output = StringIO()
    with pytest.raises(CommandError):
        call_command("search_cutover", "external", stdout=output)
    report = json.loads(output.getvalue())
    assert not report["ready"]
    assert report["checks"]["remote_readiness"] is False
    assert list(Document.objects.values()) == before


def test_rollback_requires_persisted_freshness(api, documents, remote, settings):
    backend = get_backend()
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = False
    with mock.patch.object(
        backend,
        "_build_tantivy_doc",
        side_effect=AssertionError("write disabled"),
    ):
        backend.add_or_update(documents[0])
        backend.remove(documents[1].pk)
        with backend.batch_update() as batch:
            batch.add_or_update_ids([documents[2].pk])
    assert SearchLegacyIndexState.objects.get(pk=1).stale
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = True
    settings.SEARCH_MODE = "legacy"
    assert api.get("/api/documents/", {"query": QUERY}).status_code == 503
    with pytest.raises(ExternalSearchAPIError):
        ensure_legacy_ready()
    remote.assert_not_called()


def test_disabled_legacy_writes_do_not_open_or_recreate_index(settings):
    reset_backend()
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = False
    with mock.patch(
        "documents.search._backend.TantivyBackend.open",
        side_effect=AssertionError("opened disabled index"),
    ):
        get_backend().remove(5)
    assert SearchLegacyIndexState.objects.get(pk=1).stale


def test_rollback_allowed_preserves_sync_state(api, documents, remote, settings):
    pending = SearchSyncState.objects.create(
        document_id=documents[0].pk,
        payload_hash="pending",
    )
    before = list(Document.objects.values())
    settings.SEARCH_MODE = "external"
    settings.SEARCH_MODE = "legacy"
    ensure_legacy_ready()
    assert api.get("/api/documents/", {"query": QUERY}).status_code == 200
    pending.refresh_from_db()
    assert pending.source_version == 1
    assert pending.last_synced_version == 0
    assert list(Document.objects.values()) == before
    remote.assert_not_called()


def test_successful_full_reindex_clears_rollback_block(documents):
    mark_legacy_stale()
    call_command("document_index", "reindex", verbosity=0)
    assert not SearchLegacyIndexState.objects.get(pk=1).stale
    ensure_legacy_ready()


def test_failed_reindex_keeps_block(documents):
    mark_legacy_stale()
    with mock.patch(
        "documents.search._backend.TantivyBackend.rebuild",
        side_effect=RuntimeError("failed"),
    ):
        with pytest.raises(RuntimeError):
            call_command("document_index", "reindex", verbosity=0)
    assert SearchLegacyIndexState.objects.get(pk=1).stale


def test_concurrent_gap_cannot_be_cleared_by_reindex(documents):
    with mock.patch(
        "documents.search._backend.TantivyBackend.rebuild",
        side_effect=lambda *args, **kwargs: mark_legacy_stale(),
    ):
        with pytest.raises(CommandError):
            call_command("document_index", "reindex", verbosity=0)
    assert SearchLegacyIndexState.objects.get(pk=1).stale


def test_if_needed_does_not_certify_stale_data(documents):
    mark_legacy_stale()
    call_command("document_index", "reindex", if_needed=True, stdout=StringIO())
    assert SearchLegacyIndexState.objects.get(pk=1).stale


@pytest.mark.parametrize("mode", ["legacy", "shadow", "external"])
def test_external_intents_independent_from_read_mode(documents, settings, mode):
    settings.SEARCH_MODE = mode
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with mock.patch.object(sync_document_to_search, "apply_async"):
        document = documents[0]
        schedule_document_search_sync(document.pk, publish=False)
        state = SearchSyncState.objects.get(pk=document.pk)
        version = state.source_version
        document.content = "updated OCR"
        document.save()
        state.refresh_from_db()
        assert state.source_version > version
        document.delete()
        state.refresh_from_db()
        assert state.desired_operation == "DELETE"
        assert state.last_synced_version == 0


def test_uuid_token_is_never_logged_as_correlation(settings):
    token = str(uuid4())
    settings.SEARCH_SERVICE_TOKEN = token
    assert correlation_id(token) != token
    assert correlation_id("raw sensitive query") != "raw sensitive query"


def test_shadow_http_uses_own_timeouts_and_authorized_scope(
    api,
    documents,
    settings,
    monkeypatch,
    httpx_mock,
):
    settings.SEARCH_MODE = "shadow"
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )
    request_id = str(uuid4())

    def receive(request):
        assert request.headers["X-Request-ID"] == request_id
        assert (
            request.extensions["timeout"]["connect"]
            == settings.SEARCH_SHADOW_CONNECT_TIMEOUT
        )
        assert request.extensions["timeout"]["read"] == settings.SEARCH_SHADOW_TIMEOUT
        payload = json.loads(request.content)
        assert payload["authorization_scope"] == {
            "allowed_document_ids": [doc.pk for doc in documents],
        }
        assert payload["pagination"] == {"page": 2, "page_size": 2}
        return httpx.Response(
            200,
            json={
                "results": [{"document_id": doc.pk} for doc in documents[2:4]],
                "pagination": {"page": 2, "page_size": 2, "total": 5},
            },
        )

    httpx_mock.add_callback(receive)
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "ordering": "id", "page": 2, "page_size": 2},
        HTTP_X_REQUEST_ID=request_id,
    )
    assert response.status_code == 200
    assert len(httpx_mock.get_requests()) == 1


def test_shadow_logs_membership_and_total_divergences(
    api,
    documents,
    remote,
    settings,
    caplog,
):
    def subset(query, *, scope, request_id=None):
        return SearchResponse(
            results=[SearchHit(document_id=documents[0].pk)],
            pagination=SearchResultPagination(**query.pagination.model_dump(), total=1),
        )

    remote.side_effect = subset
    settings.SEARCH_MODE = "shadow"
    with caplog.at_level(logging.INFO, logger="paperless.search.remote"):
        response = api.get("/api/documents/", {"query": QUERY, "ordering": "id"})
    assert response.data["count"] == 5
    record = next(record for record in caplog.records if hasattr(record, "divergences"))
    assert record.divergences == {"total": 1, "legacy_only": 4}


@mock.patch("documents.search.cutover.SearchClient.get_capabilities")
def test_connection_probe_has_empty_validated_scope(capabilities, user, remote):
    from documents.search.remote.schemas import CapabilitiesResponse
    from documents.tests.search.test_remote_contract import capabilities as metadata

    capabilities.return_value = CapabilitiesResponse.model_validate(metadata())
    report = cutover_report("external", probe_user=user)
    assert report["checks"]["connection_probe"] == "ok"
    assert report["checks"]["m2m_credentials"] is True
    assert report["checks"]["remote_readiness"] is True
    assert not report["ready"]
    remote.assert_called_once()
    scope = remote.call_args.kwargs["scope"]
    assert scope.user_id == user.pk
    assert scope.allowed_document_ids == ()


def test_connection_probe_does_not_bypass_user_permissions(remote):
    user = UserFactory()
    report = cutover_report("external", probe_user=user)
    assert report["checks"]["connection_probe"] == "SearchUserPermissionError"
    remote.assert_not_called()


@mock.patch("documents.search.cutover.SearchClient.get_capabilities")
def test_connection_probe_failure_is_sanitized(capabilities, user, remote):
    from documents.search.remote.schemas import CapabilitiesResponse
    from documents.tests.search.test_remote_contract import capabilities as metadata

    capabilities.return_value = CapabilitiesResponse.model_validate(metadata())
    remote.side_effect = SearchAuthenticationError("private token and remote body")
    report = cutover_report("external", probe_user=user)
    assert report["checks"]["connection_probe"] == "SearchAuthenticationError"
    assert "private token" not in json.dumps(report)


@mock.patch(
    "documents.search.cutover.SearchClient.get_capabilities",
    side_effect=SearchConnectionError("unreachable"),
)
def test_failed_reconciliation_cannot_be_hidden_by_new_backfill(_capabilities):
    SearchSyncRun.objects.create(operation="reconcile", status="failed")
    SearchSyncRun.objects.create(operation="backfill", status="completed")
    report = cutover_report("external")
    assert not report["ready"]
    assert "remote_probe_failed" in report["blockers"]


@pytest.mark.parametrize("command", ["reindex", "optimize"])
def test_legacy_maintenance_flags(settings, command):
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = False
    if command == "reindex":
        with pytest.raises(CommandError):
            call_command("document_index", command)
    else:
        call_command("document_index", command)


def test_shadow_transport_budget_rejects_trickling_response(monkeypatch, httpx_mock):
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )
    ticks = iter((0.0, 2.0, 3.0))
    monkeypatch.setattr("documents.search.remote.client.monotonic", lambda: next(ticks))
    httpx_mock.add_response(
        json={"results": [], "pagination": {"page": 1, "page_size": 20, "total": 0}},
    )
    config = SearchServiceConfig(
        url="https://search.internal/",
        token="test-token",
        read_timeout=0.5,
        operation_timeout=0.5,
    )
    with SearchClient(config) as client:
        with pytest.raises(SearchTimeoutError):
            client.search_documents(
                SearchQuery(query="probe"),
                scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=()),
            )


def test_shadow_response_size_is_bounded(monkeypatch, httpx_mock):
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )
    httpx_mock.add_response(content=b"x" * (2 * 1024 * 1024 + 1))
    config = SearchServiceConfig(
        url="https://search.internal/",
        token="test-token",
        operation_timeout=2.0,
    )
    with SearchClient(config) as client:
        with pytest.raises(SearchResponseError):
            client.search_documents(
                SearchQuery(query="probe"),
                scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=()),
            )
