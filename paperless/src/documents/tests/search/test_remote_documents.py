"""PAPERLESS-06 public API compatibility and fail-closed SEARCH integration."""

from __future__ import annotations

import json
from datetime import UTC
from datetime import date
from datetime import datetime
from unittest import mock
from urllib.parse import parse_qs
from urllib.parse import urlparse

import httpx
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from guardian.shortcuts import remove_perm

from documents.models import Document
from documents.models import Note
from documents.search import get_backend
from documents.search.remote.documents import DocumentSearchPlan
from documents.search.remote.documents import document_search_hits
from documents.search.remote.documents import execute_document_search
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchAuthorizationError
from documents.search.remote.exceptions import SearchConfigurationError
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchRemoteError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchScopeResolutionError
from documents.search.remote.exceptions import SearchScopeTooLargeError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.schemas import SearchHighlight
from documents.search.remote.schemas import SearchHighlightSpan
from documents.search.remote.schemas import SearchHit
from documents.search.remote.schemas import SearchPagination
from documents.search.remote.schemas import SearchQuery
from documents.search.remote.schemas import SearchResponse
from documents.search.remote.schemas import SearchResultPagination
from documents.search.remote.schemas import SearchSort
from paperless.network import PinnedHostHTTPTransport
from paperless_testing.factories import CorrespondentFactory
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import DocumentTypeFactory
from paperless_testing.factories import TagFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global
from paperless_testing.permissions import grant_object

pytestmark = [pytest.mark.django_db, pytest.mark.api]
QUERY = "created:[2026-01-01 TO 2026-12-31]"


@pytest.fixture(autouse=True)
def search_settings(settings, paperless_dirs, monkeypatch):
    # These adapter tests assume operational cutover validation already passed.
    # PAPERLESS-08 readiness failures are exercised in test_routing.py.
    monkeypatch.setattr("documents.search.cutover.ensure_external_ready", lambda: None)
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = True
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_SERVICE_URL = "https://search.internal/"
    settings.SEARCH_SERVICE_TOKEN = "internal-test-token"


@pytest.fixture
def user():
    user = UserFactory()
    grant_global(user, "view_document")
    return user


@pytest.fixture
def api(rest_api_client, user):
    rest_api_client.force_authenticate(user)
    rest_api_client.credentials(HTTP_ACCEPT="application/json; version=10")
    return rest_api_client


@pytest.fixture
def documents(user):
    return [
        DocumentFactory(
            title=f"invoice {index}",
            content="bank payment",
            created=date(2026, 1, index),
            owner=user,
        )
        for index in range(1, 6)
    ]


def response_for(ids, query, *, total=None):
    return SearchResponse(
        results=[
            SearchHit(document_id=pk, score=1.0, snippet="private snippet")
            for pk in ids
        ],
        pagination=SearchResultPagination(
            **query.pagination.model_dump(),
            total=len(ids) if total is None else total,
        ),
    )


@pytest.fixture
def remote():
    """Deterministic service double. Ranking ties use ID ascending in SEARCH."""

    def search(query, *, scope):
        rows = Document.objects.filter(pk__in=scope.allowed_document_ids)
        field = {
            "relevance": "id",
            "title": "title",
            "document_id": "id",
            "created_at": "created",
            "modified_at": "modified",
        }[query.sort.field]
        ordering = field
        if query.sort.field != "relevance" and query.sort.direction == "desc":
            ordering = f"-{field}"
        ids = list(rows.order_by(ordering, "id").values_list("pk", flat=True))
        offset = (query.pagination.page - 1) * query.pagination.page_size
        return response_for(
            ids[offset : offset + query.pagination.page_size],
            query,
            total=len(ids),
        )

    with mock.patch(
        "documents.search.remote.client.SearchClient.search_documents",
        side_effect=search,
    ) as client:
        with mock.patch(
            "documents.search.get_backend",
            side_effect=AssertionError("Legacy search used in external mode"),
        ):
            yield client


@pytest.mark.parametrize(
    "mode,value",
    [
        ("text", "bank"),
        ("text", "pass word"),
        ("text", ""),
        ("title_search", "invoice"),
        ("query", "bank"),
        ("query", "title:bank"),
        ("query", "bank AND payment"),
        ("query", "bank*"),
        ("query", "created:today"),
        ("query", "created:2026 OR title:bank"),
    ],
)
def test_supported_text_modes_are_translated(api, remote, mode, value):
    response = api.get("/api/documents/", {mode: value})
    assert response.status_code == 200
    assert remote.call_args.args[0].mode == (
        "simple"
        if mode == "text" and value
        else "title"
        if mode == "title_search"
        else "advanced"
    )


@pytest.mark.parametrize(
    "query",
    ["created:2026-02-30", "a" * 4097],
)
def test_invalid_query(api, remote, query):
    assert api.get("/api/documents/", {"query": query}).status_code == 400
    remote.assert_not_called()


def test_conflicting_modes(api, remote):
    assert (
        api.get("/api/documents/", {"query": QUERY, "text": "bank"}).status_code == 400
    )
    remote.assert_not_called()


def test_supported_advanced_date_query_and_public_shape(api, documents, remote):
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "fields": "id,title,content"},
    )
    assert response.status_code == 200
    assert set(response.data) == {
        "count",
        "next",
        "previous",
        "results",
        "corrected_query",
    }
    assert response.data["count"] == 5
    assert response.data["next"] is None
    assert response.data["previous"] is None
    assert [row["id"] for row in response.data["results"]] == [
        doc.pk for doc in documents
    ]
    assert response.data["results"][0] == {
        "id": documents[0].pk,
        "title": "invoice 1",
        "content": "bank payment",
        "__search_hit__": {
            "score": 1.0,
            "highlights": "",
            "note_highlights": None,
            "rank": 1,
        },
    }
    query = remote.call_args.args[0]
    assert query.query == ""
    assert query.filters.created_at_from == datetime(2026, 1, 1, tzinfo=UTC)
    assert remote.call_count == 1


def test_exact_created_date(api, documents, remote):
    response = api.get("/api/documents/", {"query": "created:2026-01-03"})
    assert response.status_code == 200
    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == documents[2].pk
    assert remote.call_args.kwargs["scope"].allowed_document_ids == (documents[2].pk,)


def test_no_results_and_empty_scope(api, remote, user):
    DocumentFactory(owner=UserFactory(), created=date(2026, 1, 1))
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == 200
    assert response.data["results"] == []
    assert response.data["count"] == 0
    assert remote.call_args.kwargs["scope"].allowed_document_ids == ()


def test_filter_only_listing_uses_search_and_preserves_document_serializer(
    api, documents, remote,
):
    response = api.get("/api/documents/", {"id": documents[1].pk})
    assert response.status_code == 200
    assert response.data["count"] == 1
    assert "__search_hit__" not in response.data["results"][0]
    remote.assert_called_once()
    assert remote.call_args.kwargs["scope"].allowed_document_ids == (documents[1].pk,)
    assert "corrected_query" not in response.data


def test_combined_filters_constrain_scope_before_remote_pagination(
    api,
    documents,
    remote,
):
    first, second = TagFactory(), TagFactory()
    correspondent = CorrespondentFactory()
    document_type = DocumentTypeFactory()
    for doc in documents[:3]:
        doc.tags.add(first)
    documents[1].tags.add(second)
    documents[1].correspondent = correspondent
    documents[1].document_type = document_type
    documents[1].save()
    response = api.get(
        "/api/documents/",
        {
            "query": QUERY,
            "tags__id__all": f"{first.pk},{second.pk}",
            "correspondent__id": correspondent.pk,
            "document_type__id": document_type.pk,
            "page_size": 1,
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 1
    assert response.data["results"][0]["id"] == documents[1].pk
    assert remote.call_args.kwargs["scope"].allowed_document_ids == (documents[1].pk,)
    query = remote.call_args.args[0]
    assert query.filters.correspondent_ids == [correspondent.pk]
    assert query.filters.document_type_ids == [document_type.pk]


def test_or_filters_and_exclusions(api, documents, remote):
    first, second = TagFactory(), TagFactory()
    documents[0].tags.add(first)
    documents[1].tags.add(second)
    documents[2].tags.add(first, second)
    response = api.get(
        "/api/documents/",
        {
            "query": QUERY,
            "tags__id__in": f"{first.pk},{second.pk}",
            "id__in": f"{documents[0].pk},{documents[1].pk}",
            "page_size": 1,
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 2
    assert set(remote.call_args.kwargs["scope"].allowed_document_ids) == {
        documents[0].pk,
        documents[1].pk,
    }
    assert remote.call_args.args[0].filters.tag_ids == []


def test_invalid_filter_is_rejected_before_http(api, remote):
    assert (
        api.get(
            "/api/documents/",
            {"query": QUERY, "created__gte": "invalid"},
        ).status_code
        == 400
    )
    remote.assert_not_called()


@pytest.mark.parametrize(
    "ordering,field,direction",
    [
        ("", "relevance", "desc"),
        ("-score", "relevance", "desc"),
        ("score", "relevance", "asc"),
        ("-created", "created_at", "desc"),
        ("created", "created_at", "asc"),
        ("-modified", "modified_at", "desc"),
        ("id", "document_id", "asc"),
    ],
)
def test_sort_is_sent_before_pagination(
    api,
    documents,
    remote,
    ordering,
    field,
    direction,
):
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "ordering": ordering, "page_size": 2},
    )
    assert response.status_code == 200
    assert remote.call_args.args[0].sort == SearchSort(field=field, direction=direction)
    expected = documents[-1:-3:-1] if ordering == "-created" else documents[:2]
    if ordering != "-modified":
        assert [row["id"] for row in response.data["results"]] == [
            doc.pk for doc in expected
        ]


@pytest.mark.parametrize(
    "ordering",
    ["nonsense"],
)
def test_unsupported_sort_has_no_local_page_approximation(api, remote, ordering):
    assert (
        api.get("/api/documents/", {"query": QUERY, "ordering": ordering}).status_code
        == 400
    )
    remote.assert_not_called()


@pytest.mark.parametrize(
    "page,expected,next_page,previous_page",
    [
        (1, [0, 1], "2", None),
        (2, [2, 3], "3", None),
        (3, [4], None, "2"),
    ],
)
def test_remote_pages_counts_links_and_ranks(
    api,
    documents,
    remote,
    page,
    expected,
    next_page,
    previous_page,
):
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "page_size": 2, "page": page},
    )
    assert response.status_code == 200
    assert response.data["count"] == 5
    assert [row["id"] for row in response.data["results"]] == [
        documents[index].pk for index in expected
    ]
    assert [row["__search_hit__"]["rank"] for row in response.data["results"]] == [
        index + 1 for index in expected
    ]
    for name, target in (("next", next_page), ("previous", previous_page)):
        link = response.data[name]
        if name == "previous" and page == 2:
            assert "page" not in parse_qs(urlparse(link).query)
        elif target is None:
            assert link is None
        else:
            params = parse_qs(urlparse(link).query)
            assert params["page"] == [target]
            assert params["query"] == [QUERY]
            assert params["page_size"] == ["2"]
    assert remote.call_count == 1


def test_last_page_alias(api, documents, remote):
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "page_size": 2, "page": "last"},
    )
    assert response.status_code == 200
    assert [row["id"] for row in response.data["results"]] == [documents[-1].pk]
    assert remote.call_count == 2


@pytest.mark.parametrize("page", ["invalid", "0", "-1", "4"])
def test_out_of_range_page(api, documents, remote, page):
    assert (
        api.get(
            "/api/documents/",
            {"query": QUERY, "page_size": 2, "page": page},
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "page_size,expected_size,status_code",
    [
        (100, 100, 200),
        (101, None, 400),
        (100001, None, 400),
        (0, 25, 200),
        ("invalid", 25, 200),
    ],
)
def test_page_size_limits(api, remote, page_size, expected_size, status_code):
    response = api.get("/api/documents/", {"query": QUERY, "page_size": page_size})
    assert response.status_code == status_code
    if status_code == 200:
        assert remote.call_args.args[0].pagination.page_size == expected_size
    else:
        remote.assert_not_called()


def test_result_window_is_explicit(api, remote):
    assert (
        api.get(
            "/api/documents/",
            {"query": QUERY, "page_size": 100, "page": 101},
        ).status_code
        == 400
    )
    remote.assert_not_called()


def test_legacy_all_and_selection_data_cover_all_matching_pages(api, documents, remote):
    tag = TagFactory()
    documents[0].tags.add(tag)
    api.credentials(HTTP_ACCEPT="application/json; version=9")
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "page_size": 2, "page": 2, "include_selection_data": "true"},
    )
    assert response.status_code == 200
    assert response.data["all"] == [doc.pk for doc in documents]
    assert response.data["selection_data"]["selected_tags"] == [
        {"id": tag.pk, "document_count": 1},
    ]
    assert [row["id"] for row in response.data["results"]] == [
        documents[2].pk,
        documents[3].pk,
    ]
    assert remote.call_count == 2


def test_permission_required_before_remote(api, user, remote):
    user.user_permissions.clear()
    user = type(user).objects.get(pk=user.pk)
    api.force_authenticate(user)
    assert api.get("/api/documents/", {"query": QUERY}).status_code == 403
    remote.assert_not_called()


def test_authorized_root_units_and_effective_content(api, user, remote):
    root = DocumentFactory(owner=user, created=date(2026, 1, 1), content="root content")
    version = DocumentFactory(
        root_document=root,
        version_index=1,
        content="latest content",
        owner=None,
    )
    deleted = DocumentFactory(owner=user, created=date(2026, 1, 1))
    deleted.delete()
    hidden = DocumentFactory(owner=UserFactory(), created=date(2026, 1, 1))
    grant_object(user, hidden, "view_document")
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == 200
    assert response.data["count"] == 2
    rows = {row["id"]: row for row in response.data["results"]}
    assert rows[root.pk]["content"] == "latest content"
    assert rows[root.pk]["versions"][0]["id"] == version.pk
    assert set(remote.call_args.kwargs["scope"].allowed_document_ids) == {
        root.pk,
        hidden.pk,
    }


@pytest.mark.parametrize(
    "kind",
    ["hidden", "deleted", "missing", "version", "duplicate"],
)
def test_untrusted_hit_rejects_entire_public_response(
    api,
    user,
    documents,
    remote,
    kind,
):
    if kind == "hidden":
        pk = DocumentFactory(owner=UserFactory()).pk
    elif kind == "deleted":
        deleted = DocumentFactory(owner=user)
        deleted.delete()
        pk = deleted.pk
    elif kind == "version":
        pk = DocumentFactory(root_document=documents[0], owner=user).pk
    else:
        pk = documents[0].pk if kind == "duplicate" else 987654321
    remote.side_effect = lambda query, **kwargs: response_for(
        [pk, pk] if kind == "duplicate" else [pk],
        query,
    )
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == 502
    assert "private snippet" not in str(response.data)
    assert "results" not in response.data


def test_permission_revoked_off_page_rejects_total(api, user, documents, remote):
    shared = DocumentFactory(owner=UserFactory(), created=date(2026, 1, 1))
    grant_object(user, shared, "view_document")

    def revoke(query, **kwargs):
        remove_perm("view_document", user, shared)
        return response_for([documents[0].pk], query, total=6)

    remote.side_effect = revoke
    assert (
        api.get("/api/documents/", {"query": QUERY, "page_size": 1}).status_code == 502
    )


def test_relational_filter_change_during_search_rejects_total(api, documents, remote):
    def mutate(query, **kwargs):
        Document.objects.filter(pk=documents[0].pk).update(title="changed")
        return response_for([documents[0].pk], query)

    remote.side_effect = mutate
    assert (
        api.get(
            "/api/documents/",
            {"query": QUERY, "title__icontains": "invoice"},
        ).status_code
        == 502
    )


@pytest.mark.parametrize(
    "failure,status_code",
    [
        (SearchConnectionError, 503),
        (SearchTimeoutError, 504),
        (SearchUnavailableError, 503),
        (SearchAuthenticationError, 502),
        (SearchAuthorizationError, 502),
        (SearchContractError, 400),
        (SearchResponseError, 502),
        (SearchScopeViolationError, 502),
        (SearchScopeTooLargeError, 503),
        (SearchScopeResolutionError, 503),
        (SearchConfigurationError, 503),
        (SearchRemoteError, 502),
    ],
)
def test_remote_failure_is_safe_and_never_becomes_empty_success(
    api,
    remote,
    failure,
    status_code,
):
    remote.side_effect = failure("private response body and internal-test-token")
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == status_code
    assert "results" not in response.data
    assert "private response" not in str(response.data)
    assert "internal-test-token" not in str(response.data)


def test_scope_limit_applies_after_combined_filtering(
    api,
    documents,
    remote,
    monkeypatch,
):
    monkeypatch.setattr("documents.search.remote.authorization.MAX_SEARCH_SCOPE_IDS", 2)
    assert (
        api.get("/api/documents/", {"query": QUERY, "id": documents[0].pk}).status_code
        == 200
    )
    remote.reset_mock()
    assert api.get("/api/documents/", {"query": QUERY}).status_code == 503
    remote.assert_not_called()


def test_hydration_and_serialization_queries_do_not_grow_per_document(
    api,
    documents,
    remote,
    user,
):
    for doc in documents:
        Note.objects.create(document=doc, note="note", user=user)
    with CaptureQueriesContext(connection) as small:
        response = api.get(
            "/api/documents/",
            {"query": QUERY, "page_size": 1, "full_perms": "true"},
        )
        assert response.status_code == 200
    with CaptureQueriesContext(connection) as large:
        response = api.get(
            "/api/documents/",
            {"query": QUERY, "page_size": 5, "full_perms": "true"},
        )
        assert response.status_code == 200
    assert len(large) <= len(small) + 2


def test_remote_order_and_metadata_are_preserved_without_recomputing_scores(
    user,
    documents,
):
    query = SearchQuery(query="bank", pagination=SearchPagination(page_size=2))
    raw = response_for([documents[2].pk, documents[0].pk], query, total=5)
    rich = raw.model_copy(
        update={
            "results": [
                SearchHit(
                    document_id=documents[2].pk,
                    score=4.5,
                    snippet="retained snippet",
                    highlights=[
                        SearchHighlight(
                            field="content",
                            fragment="<img> bank & payment",
                            spans=[SearchHighlightSpan(start=6, end=10)],
                        ),
                    ],
                ),
                SearchHit(document_id=documents[0].pk, score=4.5),
            ],
        },
    )
    client = mock.Mock()
    client.search_documents.return_value = rich
    plan = DocumentSearchPlan(
        query=query,
        documents=Document.objects.all(),
        last_page=False,
    )
    page = execute_document_search(
        user,
        plan,
        client=client,
        include_all_ids=False,
    )
    assert page.response.results[0].snippet == "retained snippet"
    hits = document_search_hits(page.response)
    assert [hit["id"] for hit in hits] == [documents[2].pk, documents[0].pk]
    assert [hit["score"] for hit in hits] == [4.5, 4.5]
    assert hits[0]["highlights"]["content"] == "&lt;img&gt; <b>bank</b> &amp; payment"


def test_disabled_external_mode_preserves_legacy_text_and_title_search(
    api,
    settings,
    documents,
):
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    backend = get_backend()
    for doc in documents:
        backend.add_or_update(doc)
    with mock.patch(
        "documents.search.remote.client.SearchClient.search_documents",
    ) as remote:
        for mode, value in (
            ("text", "ank"),
            ("title_search", "voice"),
            ("query", "content:bank"),
        ):
            response = api.get("/api/documents/", {mode: value})
            assert response.status_code == 200
            assert response.data["count"] == 5
        remote.assert_not_called()


@pytest.mark.parametrize("query", ["created:2026-01-03", QUERY])
@pytest.mark.parametrize("version", [9, 10])
def test_deterministic_legacy_external_contract_compatibility(
    api,
    settings,
    documents,
    query,
    version,
):
    backend = get_backend()
    for doc in documents:
        backend.add_or_update(doc)
    params = {
        "query": query,
        "ordering": "-created",
        "page_size": 2,
        "fields": "id,title,content,versions",
    }
    api.credentials(HTTP_ACCEPT=f"application/json; version={version}")
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    legacy = api.get("/api/documents/", params)
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = True
    with mock.patch(
        "documents.search.remote.client.SearchClient.search_documents",
    ) as client:

        def search(criteria, *, scope):
            ids = list(
                Document.objects.filter(pk__in=scope.allowed_document_ids)
                .order_by("-created", "id")
                .values_list("pk", flat=True),
            )
            return response_for(
                ids[: criteria.pagination.page_size],
                criteria,
                total=len(ids),
            )

        client.side_effect = search
        external = api.get("/api/documents/", params)
    assert legacy.status_code == external.status_code == 200
    assert set(legacy.data) == set(external.data)
    for key in ("count", "next", "previous", "corrected_query"):
        assert legacy.data[key] == external.data[key]
    if version == 9:
        assert list(legacy.data["all"]) == external.data["all"]
    for old, new in zip(legacy.data["results"], external.data["results"], strict=True):
        old, new = dict(old), dict(new)
        old.pop("__search_hit__")
        new.pop("__search_hit__")
        assert old == new


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )


def test_http_contract_uses_m2m_and_backend_scope(
    api,
    documents,
    httpx_mock,
    transport,
):
    def respond(request):
        body = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer internal-test-token"
        assert "cookie" not in request.headers
        assert body["authorization_scope"] == {
            "allowed_document_ids": [doc.pk for doc in documents],
        }
        assert body["query"] == ""
        assert body["pagination"] == {"page": 2, "page_size": 2}
        assert body["sort"] == {"field": "created_at", "direction": "asc"}
        return httpx.Response(
            200,
            json={
                "results": [
                    {"document_id": doc.pk, "score": 0.0} for doc in documents[2:4]
                ],
                "pagination": {"page": 2, "page_size": 2, "total": 5},
            },
        )

    httpx_mock.add_callback(respond, url="https://search.internal/internal/v1/search")
    with mock.patch(
        "documents.search.get_backend",
        side_effect=AssertionError("Legacy search called"),
    ):
        response = api.get(
            "/api/documents/",
            {"query": QUERY, "ordering": "created", "page_size": 2, "page": 2},
        )
    assert response.status_code == 200
    assert response.data["count"] == 5
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize(
    "remote_status,public_status",
    [
        (400, 400),
        (401, 502),
        (403, 502),
        (422, 400),
        (429, 503),
        (500, 503),
        (503, 503),
    ],
)
def test_real_client_http_errors_preserve_failure(
    api,
    httpx_mock,
    transport,
    remote_status,
    public_status,
):
    httpx_mock.add_response(status_code=remote_status, text="private remote error")
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == public_status
    assert "private remote error" not in str(response.data)


@pytest.mark.parametrize(
    "payload",
    [{}, {"results": [], "pagination": {"page": 2, "page_size": 25, "total": 0}}],
)
def test_incompatible_http_response(api, httpx_mock, transport, payload):
    httpx_mock.add_response(json=payload)
    assert api.get("/api/documents/", {"query": QUERY}).status_code == 502


@pytest.mark.parametrize(
    "failure,expected",
    [(httpx.ConnectError, 503), (httpx.ReadTimeout, 504)],
)
def test_real_transport_failures(api, httpx_mock, transport, failure, expected):
    httpx_mock.add_exception(failure("private network information"))
    response = api.get("/api/documents/", {"query": QUERY})
    assert response.status_code == expected
    assert "private network" not in str(response.data)


def test_tag_and_and_correspondent_or_dtos(api, documents, remote):
    first, second = TagFactory(), TagFactory()
    correspondent = CorrespondentFactory()
    for document in documents[:2]:
        document.tags.add(first, second)
        document.correspondent = correspondent
        document.save()
    response = api.get(
        "/api/documents/",
        {
            "query": QUERY,
            "tags__id__all": f"{first.pk},{second.pk},{first.pk}",
            "correspondent__id__in": str(correspondent.pk),
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 2
    filters = remote.call_args.args[0].filters
    assert filters.tag_ids == [first.pk, second.pk]
    assert filters.correspondent_ids == [correspondent.pk]


def test_custom_field_and_tag_exclusion_scope(api, documents, remote):
    from documents.models import CustomField
    from documents.models import CustomFieldInstance

    field = CustomField.objects.create(
        name="Reviewed",
        data_type=CustomField.FieldDataType.BOOL,
    )
    CustomFieldInstance.objects.create(
        document=documents[1],
        field=field,
        value_bool=True,
    )
    excluded = TagFactory()
    documents[2].tags.add(excluded)
    response = api.get(
        "/api/documents/",
        {
            "query": QUERY,
            "custom_field_query": json.dumps([field.pk, "exact", True]),
            "tags__id__none": str(excluded.pk),
        },
    )
    assert response.status_code == 200
    assert response.data["count"] == 1
    assert remote.call_args.kwargs["scope"].allowed_document_ids == (documents[1].pk,)


def test_stable_relevance_ties_do_not_duplicate_between_pages(api, documents, remote):
    Document.objects.filter(pk__in=[doc.pk for doc in documents]).update(
        created=date(2026, 1, 1),
    )
    ids = []
    for page in range(1, 4):
        response = api.get(
            "/api/documents/",
            {"query": QUERY, "ordering": "-score", "page_size": 2, "page": page},
        )
        assert response.status_code == 200
        ids.extend(row["id"] for row in response.data["results"])
    assert ids == [doc.pk for doc in documents]
    assert len(ids) == len(set(ids))


def test_oversized_all_result_set_is_rejected_explicitly(user, monkeypatch):
    # Lower the local window only for this test, keeping real scope validation.
    from rest_framework.exceptions import ValidationError

    monkeypatch.setattr("documents.search.remote.documents.MAX_RESULT_WINDOW", 2)
    documents = DocumentFactory.create_batch(3, owner=user)
    query = SearchQuery(query="bank", pagination=SearchPagination(page_size=1))
    client = mock.Mock()
    client.search_documents.return_value = response_for(
        [documents[0].pk],
        query,
        total=3,
    )
    plan = DocumentSearchPlan(
        query=query,
        documents=Document.objects.all(),
        last_page=False,
    )
    with pytest.raises(ValidationError, match="cannot return all"):
        execute_document_search(user, plan, client=client, include_all_ids=True)
    client.search_documents.assert_called_once()


@pytest.mark.parametrize("inconsistency", ["total", "duplicate", "order"])
def test_inconsistent_all_pages_are_rejected(api, documents, remote, inconsistency):
    def respond(query, **kwargs):
        if query.pagination.page_size == 1:
            return response_for([documents[0].pk], query, total=5)
        ids = [doc.pk for doc in documents]
        if inconsistency == "duplicate":
            ids[-1] = ids[0]
        if inconsistency == "order":
            ids.reverse()
        return response_for(ids, query, total=6 if inconsistency == "total" else 5)

    remote.side_effect = respond
    response = api.get(
        "/api/documents/",
        {"query": QUERY, "page_size": 1, "include_selection_data": "true"},
    )
    assert response.status_code == 502
    assert "selection_data" not in response.data


def test_similarity_consumer_remains_on_legacy_backend(api, documents, settings):
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    with mock.patch("documents.search.get_backend") as backend:
        backend.return_value.more_like_this_ids.return_value = [documents[1].pk]
        with mock.patch(
            "documents.search.remote.client.SearchClient.search_documents",
        ) as remote:
            response = api.get("/api/documents/", {"more_like_id": documents[0].pk})
    assert response.status_code == 200
    assert response.data["results"][0]["id"] == documents[1].pk
    remote.assert_not_called()


def test_api_never_refetches_unscoped_documents(api, documents, remote):
    with mock.patch(
        "documents.serialisers.SearchResultSerializer.fetch_documents",
        side_effect=AssertionError("Unscoped fetch"),
    ):
        assert api.get("/api/documents/", {"query": QUERY}).status_code == 200


@pytest.mark.parametrize("version", [9, 10])
def test_legacy_external_versions_permissions_and_deletion_compatibility(
    api,
    settings,
    user,
    version,
):
    root = DocumentFactory(owner=user, created=date(2026, 1, 1))
    DocumentFactory(root_document=root, version_index=1, content=root.content)
    shared = DocumentFactory(owner=UserFactory(), created=date(2026, 1, 2))
    hidden = DocumentFactory(owner=UserFactory(), created=date(2026, 1, 3))
    removed = DocumentFactory(owner=user, created=date(2026, 1, 4))
    grant_object(user, shared, "view_document")
    backend = get_backend()
    for document in (root, shared, hidden, removed):
        backend.add_or_update(document)
    removed.delete()
    api.credentials(HTTP_ACCEPT=f"application/json; version={version}")
    params = {
        "query": QUERY,
        "ordering": "created",
        "fields": "id,title,versions,owner,user_can_change",
    }
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    legacy = api.get("/api/documents/", params)
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = True

    def respond(query, *, scope):
        assert set(scope.allowed_document_ids) == {root.pk, shared.pk}
        return response_for([root.pk, shared.pk], query)

    with mock.patch(
        "documents.search.remote.client.SearchClient.search_documents",
        side_effect=respond,
    ):
        external = api.get("/api/documents/", params)
    assert legacy.status_code == external.status_code == 200
    assert legacy.data["count"] == external.data["count"] == 2
    for old, new in zip(legacy.data["results"], external.data["results"], strict=True):
        old, new = dict(old), dict(new)
        old.pop("__search_hit__")
        new.pop("__search_hit__")
        assert old == new
    if version == 9:
        assert list(legacy.data["all"]) == external.data["all"] == [root.pk, shared.pk]


@pytest.mark.parametrize("value", ["0.5", "-1", str(2**63)])
def test_empty_numeric_filter_never_builds_invalid_search_ids(api, remote, value):
    response = api.get("/api/documents/", {"query": QUERY, "correspondent__id": value})
    assert response.status_code == 200
    assert response.data["count"] == 0
    assert remote.call_args.args[0].filters.correspondent_ids == []
