"""Django IAM and the SEARCH authorization boundary, with real ORM and mocked HTTP."""

from __future__ import annotations

import json
from unittest import mock

import httpx
import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.models import Group
from django.contrib.auth.models import Permission
from django.db import DatabaseError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from guardian.shortcuts import remove_perm
from pydantic import ValidationError

from documents.models import Document
from documents.permissions import permitted_document_ids
from documents.search.remote import SearchAuthorizationScope
from documents.search.remote import SearchClient
from documents.search.remote import SearchPagination
from documents.search.remote import SearchQuery
from documents.search.remote import SearchResponse
from documents.search.remote import SearchServiceConfig
from documents.search.remote.authorization import SearchAuthorizationScopeResolver
from documents.search.remote.authorization import search_documents_for_user
from documents.search.remote.authorization import validate_search_response
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchScopeContractError
from documents.search.remote.exceptions import SearchScopeResolutionError
from documents.search.remote.exceptions import SearchScopeTooLargeError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchUserNotAuthenticatedError
from documents.search.remote.exceptions import SearchUserPermissionError
from documents.search.remote.schemas import MAX_SEARCH_SCOPE_IDS
from documents.search.remote.schemas import SearchHit
from documents.search.remote.schemas import SearchResultPagination
from paperless.network import PinnedHostHTTPTransport
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global
from paperless_testing.permissions import grant_object

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def isolated_search(settings, paperless_dirs):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False


@pytest.fixture
def user():
    instance = UserFactory()
    grant_global(instance, "view_document")
    return instance


@pytest.fixture
def resolver():
    return SearchAuthorizationScopeResolver()


@pytest.fixture
def client(monkeypatch, httpx_mock):
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )
    with SearchClient(
        SearchServiceConfig(url="https://search.internal/", token="test-service-token"),
    ) as instance:
        yield instance


def response_for(
    *ids: int,
    total: int | None = None,
    page_size: int = 20,
) -> SearchResponse:
    return SearchResponse(
        results=[
            SearchHit(document_id=pk, snippet="private snippet", highlights=[])
            for pk in ids
        ],
        pagination=SearchResultPagination(
            page=1,
            page_size=page_size,
            total=len(ids) if total is None else total,
        ),
    )


@pytest.mark.parametrize("anonymous", [None, AnonymousUser()])
def test_anonymous_rejected_before_document_lookup(resolver, anonymous):
    with mock.patch(
        "documents.search.remote.authorization.permitted_document_ids",
    ) as ids:
        with pytest.raises(SearchUserNotAuthenticatedError):
            resolver.resolve(anonymous)
        ids.assert_not_called()


@pytest.mark.parametrize("staff", [False, True])
def test_model_permission_required_even_for_owned_unowned_and_shared(
    resolver,
    *,
    staff,
):
    user = UserFactory(is_staff=staff)
    DocumentFactory(owner=user)
    DocumentFactory(owner=None)
    shared = DocumentFactory(owner=UserFactory())
    grant_object(user, shared, "view_document")
    with pytest.raises(SearchUserPermissionError):
        resolver.resolve(user)


@pytest.mark.parametrize("superuser", [False, True])
def test_inactive_users_rejected(resolver, *, superuser):
    user = UserFactory(is_active=False, is_superuser=superuser)
    grant_global(user, "view_document")
    DocumentFactory(owner=None)
    with pytest.raises(SearchUserPermissionError):
        resolver.resolve(user)


def test_reuses_native_owned_unowned_user_and_group_permissions(user, resolver):
    owner = UserFactory()
    own = DocumentFactory(owner=user)
    unowned = DocumentFactory(owner=None)
    shared = DocumentFactory(owner=owner)
    group_shared = DocumentFactory(owner=owner)
    hidden = DocumentFactory(owner=owner)
    group = Group.objects.create(name="search-readers")
    user.groups.add(group)
    grant_object(user, shared, "view_document")
    grant_object(group, group_shared, "view_document")
    # Overlapping grants must still produce one ID.
    grant_object(group, shared, "view_document")
    scope = resolver.resolve(user)
    assert scope.allowed_document_ids == tuple(
        sorted([own.pk, unowned.pk, shared.pk, group_shared.pk]),
    )
    assert set(scope.allowed_document_ids) == set(permitted_document_ids(user))
    assert hidden.pk not in scope.allowed_document_ids


def test_global_permission_and_staff_do_not_bypass_object_visibility(user, resolver):
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    own = DocumentFactory(owner=user)
    DocumentFactory(owner=UserFactory())
    assert resolver.resolve(user).allowed_document_ids == (own.pk,)


def test_superuser_receives_explicit_active_root_allowlist(resolver):
    user = UserFactory(superuser=True)
    root = DocumentFactory(owner=UserFactory())
    DocumentFactory(root_document=root, owner=None)
    deleted = DocumentFactory(owner=None)
    deleted.delete()
    scope = resolver.resolve(user)
    assert scope.allowed_document_ids == (root.pk,)
    assert json.loads(scope.model_dump_json()) == {"allowed_document_ids": [root.pk]}


def test_versions_cannot_grant_access_to_the_root(user, resolver):
    hidden_root = DocumentFactory(owner=UserFactory())
    # A publicly visible internal version and a directly granted one confer no
    # independent visibility on their root.
    DocumentFactory(root_document=hidden_root, owner=None)
    shared_version = DocumentFactory(root_document=hidden_root, owner=UserFactory())
    grant_object(user, shared_version, "view_document")
    visible_root = DocumentFactory(owner=UserFactory())
    grant_object(user, visible_root, "view_document")
    DocumentFactory(root_document=visible_root, owner=UserFactory())
    assert resolver.resolve(user).allowed_document_ids == (visible_root.pk,)


def test_deleted_roots_and_their_versions_are_excluded(user, resolver):
    root = DocumentFactory(owner=user)
    DocumentFactory(root_document=root, owner=None)
    root.delete()
    assert resolver.resolve(user).allowed_document_ids == ()


def test_empty_scope_means_zero_documents(user, resolver):
    DocumentFactory(owner=UserFactory())
    scope = resolver.resolve(user)
    assert scope.allowed_document_ids == ()
    assert validate_search_response(user, scope, response_for()).pagination.total == 0


def test_scope_deduplicates_and_hides_subject_and_ids():
    scope = SearchAuthorizationScope(user_id=97, allowed_document_ids=(123, 123, 124))
    assert scope.allowed_document_ids == (123, 124)
    assert json.loads(scope.model_dump_json()) == {"allowed_document_ids": [123, 124]}
    assert "123" not in repr(scope)
    with pytest.raises(ValidationError):
        scope.allowed_document_ids = (125,)


@pytest.mark.parametrize(
    "ids",
    [(True,), ("1",), (-1,), (0,), (1.0,), (2**63,), (None,), None],
)
def test_invalid_scope_ids_are_rejected(ids):
    with pytest.raises(ValidationError):
        SearchAuthorizationScope(user_id=1, allowed_document_ids=ids)


def test_object_permission_revocation_is_immediate(user, resolver):
    shared = DocumentFactory(owner=UserFactory())
    grant_object(user, shared, "view_document")
    assert resolver.resolve(user).allowed_document_ids == (shared.pk,)
    remove_perm("view_document", user, shared)
    assert resolver.resolve(user).allowed_document_ids == ()


def test_group_membership_addition_and_removal_are_immediate(user, resolver):
    group = Group.objects.create(name="readers")
    shared = DocumentFactory(owner=UserFactory())
    grant_object(group, shared, "view_document")
    assert resolver.resolve(user).allowed_document_ids == ()
    user.groups.add(group)
    assert resolver.resolve(user).allowed_document_ids == (shared.pk,)
    user.groups.remove(group)
    assert resolver.resolve(user).allowed_document_ids == ()


def test_group_object_permission_revocation_is_immediate(user, resolver):
    group = Group.objects.create(name="readers")
    user.groups.add(group)
    shared = DocumentFactory(owner=UserFactory())
    grant_object(group, shared, "view_document")
    assert resolver.resolve(user).allowed_document_ids == (shared.pk,)
    remove_perm("view_document", group, shared)
    assert resolver.resolve(user).allowed_document_ids == ()


def test_global_permission_uses_current_django_state_despite_cached_user(resolver):
    user = UserFactory()
    assert not user.has_perm("documents.view_document")
    grant_global(user, "view_document")
    own = DocumentFactory(owner=user)
    assert resolver.resolve(user).allowed_document_ids == (own.pk,)
    user.user_permissions.clear()
    with pytest.raises(SearchUserPermissionError):
        resolver.resolve(user)


def test_global_group_permission_uses_current_membership(resolver):
    user = UserFactory()
    group = Group.objects.create(name="global-viewers")
    group.permissions.add(Permission.objects.get(codename="view_document"))
    user.groups.add(group)
    own = DocumentFactory(owner=user)
    assert resolver.resolve(user).allowed_document_ids == (own.pk,)
    assert user.has_perm("documents.view_document")
    user.groups.remove(group)
    with pytest.raises(SearchUserPermissionError):
        resolver.resolve(user)


def test_ownership_changes_are_immediate(user, resolver):
    document = DocumentFactory(owner=user)
    assert resolver.resolve(user).allowed_document_ids == (document.pk,)
    Document.objects.filter(pk=document.pk).update(owner=UserFactory())
    assert resolver.resolve(user).allowed_document_ids == ()
    Document.objects.filter(pk=document.pk).update(owner=user)
    assert resolver.resolve(user).allowed_document_ids == (document.pk,)


@pytest.mark.parametrize("flag", ["is_active", "is_superuser"])
def test_stale_superuser_flags_do_not_grant_access(resolver, flag):
    user = UserFactory(superuser=True)
    DocumentFactory(owner=UserFactory())
    type(user).objects.filter(pk=user.pk).update(**{flag: False})
    with pytest.raises(SearchUserPermissionError):
        resolver.resolve(user)


def test_deleted_user_is_rejected(user, resolver):
    type(user).objects.filter(pk=user.pk).delete()
    with pytest.raises(SearchUserNotAuthenticatedError):
        resolver.resolve(user)


def test_scope_resolution_failure_is_sanitized_and_never_calls_http(
    user,
    client,
    httpx_mock,
    caplog,
):
    with mock.patch(
        "documents.search.remote.authorization.permitted_document_ids",
        side_effect=DatabaseError("private IDs 198273 and private document title"),
    ):
        with pytest.raises(SearchScopeResolutionError) as failure:
            search_documents_for_user(user, SearchQuery(query="query"), client=client)
    assert "198273" not in str(failure.value) + caplog.text
    assert "private document" not in str(failure.value) + caplog.text
    assert httpx_mock.get_requests() == []


def test_oversized_scope_is_rejected_without_partial_query(
    user,
    client,
    httpx_mock,
    monkeypatch,
    caplog,
):
    DocumentFactory.create_batch(3, owner=user)
    monkeypatch.setattr("documents.search.remote.authorization.MAX_SEARCH_SCOPE_IDS", 2)
    with pytest.raises(SearchScopeTooLargeError):
        search_documents_for_user(user, SearchQuery(query="query"), client=client)
    assert httpx_mock.get_requests() == []
    assert "SearchScopeTooLargeError" in caplog.text


def test_real_scope_limit_boundary():
    scope = SearchAuthorizationScope(
        user_id=1,
        allowed_document_ids=tuple(range(1, MAX_SEARCH_SCOPE_IDS + 1)),
    )
    assert len(scope.allowed_document_ids) == MAX_SEARCH_SCOPE_IDS
    with pytest.raises(SearchScopeTooLargeError):
        SearchAuthorizationScope(
            user_id=1,
            allowed_document_ids=(
                *scope.allowed_document_ids,
                MAX_SEARCH_SCOPE_IDS + 1,
            ),
        )


def test_resolver_loads_only_bounded_ids(user, resolver):
    DocumentFactory.create_batch(3, owner=user)
    with CaptureQueriesContext(connection) as queries:
        scope = resolver.resolve(user)
    document_queries = [
        q["sql"] for q in queries if 'FROM "documents_document"' in q["sql"]
    ]
    assert len(document_queries) == 1
    sql = document_queries[0]
    assert f"LIMIT {MAX_SEARCH_SCOPE_IDS + 1}" in sql
    assert '"content"' not in sql
    assert '"title"' not in sql
    assert len(scope.allowed_document_ids) == 3


@pytest.mark.parametrize("kind", ["other-owner", "deleted", "version", "unknown"])
def test_response_rejection_never_exposes_snippets(user, resolver, kind, caplog):
    own = DocumentFactory(owner=user)
    if kind == "other-owner":
        rejected = DocumentFactory(owner=UserFactory()).pk
    elif kind == "deleted":
        document = DocumentFactory(owner=user)
        document.delete()
        rejected = document.pk
    elif kind == "version":
        rejected = DocumentFactory(root_document=own, owner=None).pk
    else:
        rejected = 198273
    scope = resolver.resolve(user)
    response = response_for(rejected)
    with pytest.raises(SearchScopeViolationError) as failure:
        validate_search_response(user, scope, response)
    assert "private snippet" not in str(failure.value) + caplog.text
    assert str(rejected) not in str(failure.value) + " ".join(caplog.messages)


def test_permission_revoked_during_query_rejects_whole_response(user, resolver):
    shared = DocumentFactory(owner=UserFactory())
    grant_object(user, shared, "view_document")
    scope = resolver.resolve(user)
    remove_perm("view_document", user, shared)
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(user, scope, response_for(shared.pk))


def test_revoked_off_page_document_rejects_total(user, resolver):
    own = DocumentFactory(owner=user)
    shared = DocumentFactory(owner=UserFactory())
    grant_object(user, shared, "view_document")
    scope = resolver.resolve(user)
    remove_perm("view_document", user, shared)
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(
            user,
            scope,
            response_for(own.pk, total=2, page_size=1),
        )


def test_deleted_document_during_query_is_rejected(user, resolver):
    document = DocumentFactory(owner=user)
    scope = resolver.resolve(user)
    document.delete()
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(user, scope, response_for(document.pk))


def test_response_validation_is_batched(user, resolver):
    documents = DocumentFactory.create_batch(20, owner=user)
    scope = resolver.resolve(user)
    with CaptureQueriesContext(connection) as queries:
        validate_search_response(
            user,
            scope,
            response_for(*(doc.pk for doc in documents)),
        )
    document_queries = [q for q in queries if 'FROM "documents_document"' in q["sql"]]
    assert len(document_queries) == 1


def test_scope_cannot_be_reused_for_another_user(user, resolver):
    document = DocumentFactory(owner=user)
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(
            UserFactory(),
            resolver.resolve(user),
            response_for(document.pk),
        )


@pytest.mark.parametrize("bad_id", [True, "1", 0, -1, 2**63])
def test_invalid_returned_ids_rejected_even_from_constructed_dto(
    user,
    resolver,
    bad_id,
):
    document = DocumentFactory(owner=user)
    response = response_for(document.pk)
    invalid = response.model_copy(
        update={"results": [SearchHit.model_construct(document_id=bad_id)]},
    )
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(user, resolver.resolve(user), invalid)


def test_duplicate_hits_are_contract_violation(user, resolver):
    document = DocumentFactory(owner=user)
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(
            user,
            resolver.resolve(user),
            response_for(document.pk, document.pk),
        )


def test_backend_scope_reaches_http_before_pagination(user, client, httpx_mock):
    documents = DocumentFactory.create_batch(3, owner=user)
    DocumentFactory(owner=UserFactory())
    response = response_for(documents[0].pk, total=3, page_size=1)
    httpx_mock.add_response(json=response.model_dump(mode="json"))
    result = search_documents_for_user(
        user,
        SearchQuery(query="query", pagination=SearchPagination(page_size=1)),
        client=client,
    )
    request = httpx_mock.get_request()
    assert request.headers["Authorization"] == "Bearer test-service-token"
    body = json.loads(request.content)
    assert body["authorization_scope"] == {
        "allowed_document_ids": [doc.pk for doc in documents],
    }
    assert body["pagination"] == {"page": 1, "page_size": 1}
    assert result.pagination.total == 3
    assert result.results[0].document_id == documents[0].pk


def test_http_out_of_scope_hit_rejects_entire_response(
    user,
    client,
    httpx_mock,
    caplog,
):
    DocumentFactory(owner=user)
    hidden = DocumentFactory(owner=UserFactory())
    httpx_mock.add_response(json=response_for(hidden.pk).model_dump(mode="json"))
    with pytest.raises(SearchScopeViolationError) as failure:
        search_documents_for_user(user, SearchQuery(query="query"), client=client)
    assert "private snippet" not in str(failure.value) + caplog.text
    assert len(httpx_mock.get_requests()) == 1


def test_revocation_in_http_callback_blocks_snippets_and_total(
    user,
    client,
    httpx_mock,
    caplog,
):
    shared = DocumentFactory(owner=UserFactory())
    grant_object(user, shared, "view_document")

    def revoke(request):
        remove_perm("view_document", user, shared)
        return httpx.Response(200, json=response_for(shared.pk).model_dump(mode="json"))

    httpx_mock.add_callback(revoke)
    with pytest.raises(SearchScopeViolationError) as failure:
        search_documents_for_user(user, SearchQuery(query="query"), client=client)
    assert "private snippet" not in str(failure.value) + caplog.text
    assert len(httpx_mock.get_requests()) == 1


def test_transport_budget_rejected_before_http(
    user,
    resolver,
    client,
    httpx_mock,
    monkeypatch,
):
    DocumentFactory(owner=user)
    monkeypatch.setattr("documents.search.remote.client.MAX_SEARCH_REQUEST_BYTES", 100)
    with pytest.raises(SearchScopeTooLargeError):
        client.search_documents(
            SearchQuery(query="query"),
            scope=resolver.resolve(user),
        )
    assert httpx_mock.get_requests() == []


def test_tampered_scope_rejected_before_http(client, httpx_mock):
    invalid = SearchAuthorizationScope.model_construct(
        user_id=1,
        allowed_document_ids=(True,),
    )
    with pytest.raises(SearchContractError):
        client.search_documents(SearchQuery(query="query"), scope=invalid)
    assert httpx_mock.get_requests() == []


@pytest.mark.parametrize(
    "extra",
    [
        {"admin": True},
        {"authorized_document_ids": [1]},
        {"authorization_scope": {"allowed_document_ids": [1]}},
    ],
)
def test_query_criteria_cannot_supply_authorization(extra):
    with pytest.raises(ValidationError):
        SearchQuery(query="query", **extra)


def test_missing_defensive_scope_is_rejected(user):
    with pytest.raises(SearchScopeContractError):
        validate_search_response(user, None, response_for())


def test_defensive_lookup_failure_discards_response(user, resolver):
    document = DocumentFactory(owner=user)
    scope = resolver.resolve(user)
    with mock.patch(
        "documents.search.remote.authorization.permitted_document_ids",
        side_effect=DatabaseError("private permission state"),
    ):
        with pytest.raises(SearchScopeResolutionError):
            validate_search_response(user, scope, response_for(document.pk))


def test_new_queries_recompute_scope_without_reindexing(user, client, httpx_mock):
    shared = DocumentFactory(owner=UserFactory())
    scopes = []

    def receive(request):
        ids = json.loads(request.content)["authorization_scope"]["allowed_document_ids"]
        scopes.append(ids)
        return httpx.Response(200, json=response_for(*ids).model_dump(mode="json"))

    httpx_mock.add_callback(receive, is_reusable=True)
    query = SearchQuery(query="query")
    assert search_documents_for_user(user, query, client=client).pagination.total == 0
    grant_object(user, shared, "view_document")
    assert search_documents_for_user(user, query, client=client).pagination.total == 1
    remove_perm("view_document", user, shared)
    assert search_documents_for_user(user, query, client=client).pagination.total == 0
    assert scopes == [[], [shared.pk], []]
    assert all(request.method == "POST" for request in httpx_mock.get_requests())


@pytest.mark.parametrize("flag", ["is_active", "is_superuser"])
def test_administrator_downgraded_during_query_is_rejected(resolver, flag):
    user = UserFactory(superuser=True)
    document = DocumentFactory(owner=UserFactory())
    scope = resolver.resolve(user)
    type(user).objects.filter(pk=user.pk).update(**{flag: False})
    with pytest.raises(SearchUserPermissionError):
        validate_search_response(user, scope, response_for(document.pk))


def test_root_converted_to_internal_version_during_query_is_rejected(user, resolver):
    document = DocumentFactory(owner=user)
    scope = resolver.resolve(user)
    root = DocumentFactory(owner=user)
    Document.objects.filter(pk=document.pk).update(root_document=root)
    with pytest.raises(SearchScopeViolationError):
        validate_search_response(user, scope, response_for(document.pk))


def test_tampered_scope_is_rejected_by_defensive_validation(user):
    scope = SearchAuthorizationScope.model_construct(
        user_id=user.pk,
        allowed_document_ids=(True,),
    )
    with pytest.raises(SearchScopeContractError):
        validate_search_response(user, scope, response_for())


def test_client_rejects_response_to_empty_scope_even_without_hits(client, httpx_mock):
    httpx_mock.add_response(json=response_for(total=1).model_dump(mode="json"))
    with pytest.raises(SearchScopeViolationError):
        client.search_documents(
            SearchQuery(query="query"),
            scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=()),
        )


def test_largest_supported_scope_fits_local_transport_budget(client, httpx_mock):
    ids = tuple(range(2**63 - MAX_SEARCH_SCOPE_IDS, 2**63))
    httpx_mock.add_response(json=response_for().model_dump(mode="json"))
    client.search_documents(
        SearchQuery(query="query"),
        scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=ids),
    )
    body = json.loads(httpx_mock.get_request().content)
    allowed_ids = body["authorization_scope"]["allowed_document_ids"]
    assert len(allowed_ids) == MAX_SEARCH_SCOPE_IDS


def test_query_snapshot_is_used_after_http_mutates_original(client, httpx_mock):
    query = SearchQuery(query="query")

    def mutate(request):
        object.__setattr__(query.pagination, "page", 2)
        return httpx.Response(200, json=response_for(1).model_dump(mode="json"))

    httpx_mock.add_callback(mutate)
    result = client.search_documents(
        query,
        scope=SearchAuthorizationScope(user_id=1, allowed_document_ids=(1,)),
    )
    assert result.pagination.page == 1


def test_filter_only_query_matches_search_contract():
    from documents.search.remote import SearchFilters

    query = SearchQuery(query=" ", filters=SearchFilters(tag_ids=[1]))
    assert query.query == " "
    with pytest.raises(ValidationError):
        SearchQuery(query=" ")


def test_query_cannot_exceed_remote_result_window():
    with pytest.raises(ValidationError):
        SearchQuery(query="query", pagination=SearchPagination(page=101, page_size=100))
