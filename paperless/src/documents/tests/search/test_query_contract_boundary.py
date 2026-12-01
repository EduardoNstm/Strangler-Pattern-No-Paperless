"""Real cutover gate and the verified limits of the current remote contract.

These tests deliberately do not patch readiness, HTTP, ORM or Tantivy.
Adapter-only tests live separately in test_remote_documents.py.
"""

import json
from datetime import date
from unittest import mock

import pytest

from documents.models import SearchSyncRun
from documents.models import SearchSyncState
from documents.search.cutover import cutover_report
from documents.search.remote.authorization import SearchAuthorizationScopeResolver
from documents.search.remote.documents import ExternalSearchAPIError
from documents.search.remote.documents import translate_document_query
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.routing import SearchRoutingService
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def configuration(settings, paperless_dirs):
    settings.SEARCH_MODE = "external"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = False
    settings.SEARCH_SERVICE_URL = "http://127.0.0.1:1/"
    settings.SEARCH_SERVICE_TOKEN = "query-contract-test-token"
    with mock.patch(
        "documents.search.cutover.SearchClient.get_capabilities",
        side_effect=SearchConnectionError("unreachable"),
    ):
        yield


@pytest.fixture
def user():
    user = UserFactory()
    grant_global(user, "view_document")
    return user


@pytest.mark.parametrize("version", [9, 10])
@pytest.mark.parametrize("deprecated_flag", [False, True])
@pytest.mark.parametrize(
    "params",
    [
        {"text": "bank payment"},
        {"title_search": "invoice"},
        {"query": 'title:"invoice" OR content:bank*'},
        {"query": "created:2026-01-03"},
    ],
)
def test_runtime_gate_blocks_every_mode_even_with_clean_local_delivery(
    settings,
    paperless_dirs,
    rest_api_client,
    user,
    version,
    deprecated_flag,
    params,
):
    document = DocumentFactory(
        owner=user,
        title="invoice",
        content="bank payment",
        created=date(2026, 1, 3),
    )
    SearchSyncState.objects.create(
        document_id=document.pk,
        source_version=1,
        last_synced_version=1,
        payload_hash="0" * 64,
    )
    for operation in SearchSyncRun.Operation.values:
        SearchSyncRun.objects.create(
            operation=operation,
            status=SearchSyncRun.Status.COMPLETED,
        )
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_MODE = None if deprecated_flag else "external"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = deprecated_flag
    report = cutover_report("external")
    assert report["checks"]["active_without_sync"] == 0
    assert report["checks"]["pending_revisions"] == 0
    assert not report["ready"]
    assert "remote_probe_failed" in report["blockers"]

    rest_api_client.force_authenticate(user)
    rest_api_client.credentials(HTTP_ACCEPT=f"application/json; version={version}")
    response = rest_api_client.get(
        "/api/documents/",
        {**params, "include_selection_data": "true", "page_size": 1},
    )
    assert response.status_code == 503
    assert response.data["detail"].code == "search_cutover_blocked"
    assert "results" not in response.data
    assert not list(paperless_dirs.index_dir.iterdir())


def test_routing_gate_runs_before_either_search_implementation():
    called = []
    with pytest.raises(ExternalSearchAPIError) as raised:
        SearchRoutingService().execute(
            consumer="documents",
            legacy=lambda: called.append("legacy"),
            external=lambda: called.append("external"),
            shadow=lambda *_: called.append("shadow"),
        )
    assert raised.value.get_codes() == "search_cutover_blocked"
    assert called == []


@pytest.mark.parametrize(
    "params",
    [
        {"text": "bank"},
        {"title_search": "invoice"},
        {"query": "bank AND NOT tag:paid"},
        {"query": 'title:"bank payment"'},
        {"query": "asn:[1 TO 20]"},
    ],
)
def test_adapter_translates_the_specified_external_text_contract(params):
    query = translate_document_query(params)
    assert query.mode == (
        "simple"
        if "text" in params
        else "title"
        if "title_search" in params
        else "advanced"
    )


def test_browser_allowlist_is_not_an_authorization_source(user):
    from documents.filters import DocumentFilterSet
    from documents.models import Document

    visible = DocumentFactory(owner=user)
    hidden = DocumentFactory(owner=UserFactory())
    # Unknown browser criteria are ignored by the relational filterset; they
    # never become arguments to the backend scope resolver.
    filterset = DocumentFilterSet(
        {
            "allowed_document_ids": json.dumps([hidden.pk]),
            "authorization_scope": json.dumps({"allowed_document_ids": [hidden.pk]}),
        },
        queryset=Document.objects.all(),
        user=user,
    )
    assert filterset.is_valid()
    scope = SearchAuthorizationScopeResolver().resolve(user, documents=filterset.qs)
    assert scope.allowed_document_ids == (visible.pk,)
