"""PAPERLESS-07 secondary consumers and explicit SEARCH contract boundaries."""

from datetime import date
from unittest import mock

import pytest
from rest_framework.exceptions import ValidationError

from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import SavedView
from documents.search.remote.documents import ExternalSearchAPIError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchSimilarityUnsupportedError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.schemas import SearchHit
from documents.search.remote.schemas import SearchResponse
from documents.search.remote.schemas import SearchResultPagination
from documents.views import DocumentSelectionMixin
from paperless_ai.ai_classifier import _fulltext_similar_documents
from paperless_ai.ai_classifier import get_taxonomy_context
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import TagFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global

pytestmark = [pytest.mark.django_db, pytest.mark.api]
QUERY = "created:[2026-01-01 TO 2026-12-31]"
GLOBAL_FIELDS = {
    "total",
    "documents",
    "saved_views",
    "tags",
    "correspondents",
    "document_types",
    "storage_paths",
    "users",
    "groups",
    "mail_rules",
    "mail_accounts",
    "workflows",
    "custom_fields",
}


@pytest.fixture(autouse=True)
def external_settings(settings, paperless_dirs, monkeypatch):
    # Isolate consumer behavior from PAPERLESS-08's operational activation gate.
    monkeypatch.setattr("documents.search.cutover.ensure_external_ready", lambda: None)
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = True
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_SERVICE_URL = "https://search.internal/"
    settings.SEARCH_SERVICE_TOKEN = "test-token"


@pytest.fixture
def user():
    user = UserFactory()
    grant_global(
        user,
        "view_document",
        "change_document",
        "view_tag",
        "add_savedview",
        "view_savedview",
    )
    return user


@pytest.fixture
def api(rest_api_client, user):
    rest_api_client.force_authenticate(user)
    rest_api_client.credentials(HTTP_ACCEPT="application/json; version=10")
    return rest_api_client


@pytest.fixture
def documents(user):
    return DocumentFactory.create_batch(5, owner=user, created=date(2026, 5, 1))


@pytest.fixture(autouse=True)
def no_legacy_reads():
    with mock.patch(
        "documents.search.get_backend",
        side_effect=AssertionError("Legacy query in external mode"),
    ) as backend:
        yield backend


@pytest.fixture
def remote():
    def respond(query, *, scope):
        ids = list(
            Document.objects.filter(pk__in=scope.allowed_document_ids)
            .order_by("pk")
            .values_list("pk", flat=True),
        )
        if query.sort.field == "document_id" and query.sort.direction == "desc":
            ids.reverse()
        offset = (query.pagination.page - 1) * query.pagination.page_size
        return SearchResponse(
            results=[
                SearchHit(document_id=pk)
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


@pytest.fixture(autouse=True)
def discovery():
    from documents.search.remote.wire import SuggestResponse

    def similar(document_id, *, scope, pagination=None, request_id=None, filters=None):
        ids = [pk for pk in scope.allowed_document_ids if pk != document_id]
        size = pagination.page_size
        offset = (pagination.page - 1) * size
        return SearchResponse(
            results=[SearchHit(document_id=pk) for pk in ids[offset : offset + size]],
            pagination=SearchResultPagination(
                **pagination.model_dump(),
                total=len(ids),
            ),
        )

    with (
        mock.patch(
            "documents.search.remote.client.SearchClient.similar_documents",
            side_effect=similar,
        ),
        mock.patch(
            "documents.search.remote.client.SearchClient.suggest",
            return_value=SuggestResponse(
                suggestions=["bank"],
                index_generation="test-generation",
            ),
        ),
    ):
        yield


@pytest.mark.parametrize(
    "params",
    [{}, {"db_only": "false"}, {"db_only": "0"}, {"allowed_document_ids": "1,2"}],
)
def test_global_text_uses_authorized_search(api, documents, remote, params):
    response = api.get("/api/search/", {"query": "bank", **params})
    assert response.status_code == 200
    assert len(response.data["documents"]) == 3
    remote.assert_called_once()


def test_global_non_document_search_survives_without_document_permission(
    rest_api_client,
    remote,
):
    user = UserFactory()
    grant_global(user, "view_tag")
    tag = TagFactory(name="bank tag", owner=user)
    TagFactory(name="bank secret", owner=UserFactory())
    rest_api_client.force_authenticate(user)
    response = rest_api_client.get("/api/search/", {"query": "bank"})
    assert response.status_code == 200
    assert set(response.data) == GLOBAL_FIELDS
    assert response.data["documents"] == []
    assert [row["id"] for row in response.data["tags"]] == [tag.pk]
    assert response.data["total"] == 1
    remote.assert_not_called()


def test_global_db_only_retains_metadata_search_limit_and_displayed_total(
    api,
    user,
    remote,
    settings,
):
    settings.SEARCH_MODE = "legacy"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    visible = DocumentFactory.create_batch(5, owner=user, title="bank statement")
    DocumentFactory(owner=UserFactory(), title="bank private")
    DocumentFactory(owner=user, title="receipt", content="bank")
    tag = TagFactory(name="bank tag", owner=user)
    response = api.get("/api/search/", {"query": "bank", "db_only": "true"})
    assert response.status_code == 200
    assert set(response.data) == GLOBAL_FIELDS
    assert len(response.data["documents"]) == 3
    assert {row["id"] for row in response.data["documents"]}.issubset(
        {doc.pk for doc in visible},
    )
    assert response.data["tags"][0]["id"] == tag.pk
    assert response.data["total"] == 4
    remote.assert_not_called()


def test_global_empty_db_only_documents_preserves_other_entities(
    api,
    user,
    remote,
    settings,
):
    settings.SEARCH_MODE = "legacy"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    DocumentFactory(owner=UserFactory(), title="bank private")
    TagFactory(name="bank tag", owner=user)
    response = api.get("/api/search/", {"query": "bank", "db_only": "true"})
    assert response.status_code == 200
    assert response.data["documents"] == []
    assert response.data["total"] == 1
    remote.assert_not_called()


@pytest.mark.parametrize("query", [None, "ab", "a" * 4097])
def test_global_input_validation(api, remote, query):
    response = api.get("/api/search/", {} if query is None else {"query": query})
    assert response.status_code == 400
    remote.assert_not_called()


def test_saved_view_supported_query_reuses_list_pagination_and_filters(
    api,
    user,
    remote,
):
    tag = TagFactory(owner=user)
    docs = DocumentFactory.create_batch(4, owner=user, created=date(2026, 1, 1))
    for doc in docs:
        doc.tags.add(tag)
    DocumentFactory(owner=user, created=date(2025, 1, 1)).tags.add(tag)
    DocumentFactory(owner=UserFactory(), created=date(2026, 1, 1)).tags.add(tag)
    data = {
        "name": "Invoices",
        "sort_field": "id",
        "sort_reverse": True,
        "page_size": 2,
        "filter_rules": [
            {"rule_type": 20, "value": QUERY},
            {"rule_type": 6, "value": str(tag.pk)},
        ],
    }
    created = api.post("/api/saved_views/", data, format="json")
    assert created.status_code == 201
    saved = SavedView.objects.get(pk=created.data["id"])
    before = list(saved.filter_rules.order_by("pk").values("rule_type", "value"))
    params = {
        "query": before[0]["value"],
        "tags__id": before[1]["value"],
        "ordering": "-id",
        "page_size": saved.page_size,
        "page": 2,
    }
    response = api.get("/api/documents/", params)
    assert response.status_code == 200
    assert response.data["count"] == 4
    assert [row["id"] for row in response.data["results"]] == [docs[1].pk, docs[0].pk]
    assert set(remote.call_args.kwargs["scope"].allowed_document_ids) == {
        doc.pk for doc in docs
    }
    saved.refresh_from_db()
    assert (
        list(saved.filter_rules.order_by("pk").values("rule_type", "value")) == before
    )
    assert saved.page_size == 2
    assert saved.sort_field == "id"
    assert saved.sort_reverse is True


@pytest.mark.parametrize(
    "rule,parameter,value",
    [
        (49, "text", "bank payment"),
        (48, "title_search", "invoice"),
        (19, "title_content", "ank"),
        (1, "content__icontains", "ank"),
        (20, "query", "title:bank AND payment"),
    ],
)
def test_supported_saved_rules_remain_stored_and_execute_remotely(
    api,
    remote,
    rule,
    parameter,
    value,
):
    created = api.post(
        "/api/saved_views/",
        {
            "name": "Existing view",
            "filter_rules": [{"rule_type": rule, "value": value}],
        },
        format="json",
    )
    assert created.status_code == 201
    response = api.get("/api/documents/", {parameter: value})
    assert response.status_code == 200
    stored = api.get(f"/api/saved_views/{created.data['id']}/")
    assert stored.data["filter_rules"] == [{"rule_type": rule, "value": value}]
    assert remote.called


def test_unknown_saved_rule_is_rejected_by_existing_serializer(api):
    response = api.post(
        "/api/saved_views/",
        {"name": "Unknown", "filter_rules": [{"rule_type": 999, "value": "bank"}]},
        format="json",
    )
    assert response.status_code == 400
    assert not SavedView.objects.filter(name="Unknown").exists()


@pytest.mark.parametrize(
    "name",
    [
        "title_content",
        "content__icontains",
        "content__istartswith",
        "content__iendswith",
        "content__iexact",
        "search",
    ],
)
@pytest.mark.parametrize("with_query", [False, True])
def test_substring_filters_cannot_bypass_external_mode(api, remote, name, with_query):
    params = {name: "ank"}
    if with_query:
        params["query"] = QUERY
    response = api.get("/api/documents/", params)
    assert response.status_code == 200
    remote.assert_called_once()
    predicate = remote.call_args.args[0].filters.text[0]
    assert predicate.value == "ank"
    assert predicate.fields == (
        ["title", "content"]
        if name == "title_content"
        else ["title", "correspondent", "content"]
        if name == "search"
        else ["content"]
    )


@pytest.mark.parametrize(
    "query",
    [
        "bank AND payment",
        '"bank payment"',
        "notes:secret",
        "created:invalid",
        "created:[2026-12-01 TO 2026-01-01]",
    ],
)
def test_advanced_selection_uses_same_translation_errors(api, remote, query):
    response = api.post(
        "/api/documents/selection_data/",
        {"all": True, "filters": {"query": query}},
        format="json",
    )
    invalid = query == "created:invalid"
    assert response.status_code == (400 if invalid else 200)
    assert remote.called != invalid


def test_bulk_selection_collects_every_page_with_filtered_authorization(user, remote):
    tag = TagFactory()
    docs = DocumentFactory.create_batch(105, owner=user, created=date(2026, 1, 1))
    for doc in docs:
        doc.tags.add(tag)
    DocumentFactory(owner=UserFactory(), created=date(2026, 1, 1)).tags.add(tag)
    DocumentFactory(owner=user, created=date(2025, 1, 1)).tags.add(tag)
    ids = DocumentSelectionMixin()._resolve_document_ids(
        user=user,
        validated_data={
            "all": True,
            "filters": {"query": QUERY, "tags__id": tag.pk, "page": 9, "page_size": 1},
            "excluded_documents": [docs[0].pk],
        },
    )
    expected = {doc.pk for doc in docs[1:]}
    assert set(ids) == expected
    assert len(ids) == len(expected)
    assert [call.args[0].pagination.page for call in remote.call_args_list] == [1, 2]
    for call in remote.call_args_list:
        assert set(call.kwargs["scope"].allowed_document_ids) == expected
        assert call.args[0].pagination.page_size == 100


def test_selection_data_endpoint_uses_remote_set(api, documents, remote):
    tag = TagFactory()
    for doc in documents:
        doc.tags.add(tag)
    response = api.post(
        "/api/documents/selection_data/",
        {"all": True, "filters": {"query": QUERY}},
        format="json",
    )
    assert response.status_code == 200
    assert (
        next(
            row["document_count"]
            for row in response.data["selected_tags"]
            if row["id"] == tag.pk
        )
        == 5
    )
    assert remote.call_count == 1


def test_bulk_edit_receives_complete_remote_selection(api, documents, remote):
    with mock.patch("documents.serialisers.bulk_edit.set_correspondent") as operation:
        operation.__name__ = "set_correspondent"
        operation.return_value = "OK"
        response = api.post(
            "/api/documents/bulk_edit/",
            {
                "all": True,
                "filters": {"query": QUERY},
                "method": "set_correspondent",
                "parameters": {"correspondent": None},
            },
            format="json",
        )
    assert response.status_code == 200
    assert set(operation.call_args.args[0]) == {doc.pk for doc in documents}


def test_custom_field_substring_remains_relational_in_both_consumers(
    api,
    user,
    documents,
    remote,
):
    field = CustomField.objects.create(
        name="Reference",
        data_type=CustomField.FieldDataType.STRING,
    )
    CustomFieldInstance.objects.create(
        document=documents[1],
        field=field,
        value_text="invoice ABC123",
    )
    filters = {"query": QUERY, "custom_fields__icontains": "BC12"}
    response = api.get("/api/documents/", filters)
    assert response.status_code == 200
    assert [row["id"] for row in response.data["results"]] == [documents[1].pk]
    ids = DocumentSelectionMixin()._resolve_document_ids(
        user=user,
        validated_data={"all": True, "filters": filters},
    )
    assert ids == [documents[1].pk]
    assert remote.call_args.kwargs["scope"].allowed_document_ids == (documents[1].pk,)


@pytest.mark.parametrize("invalid_hit", ["forbidden", "duplicate", "version"])
def test_untrusted_bulk_hits_cannot_reach_selection_data(
    api,
    user,
    documents,
    remote,
    invalid_hit,
):
    ids = [doc.pk for doc in documents]
    if invalid_hit == "forbidden":
        ids[0] = DocumentFactory(owner=UserFactory()).pk
    elif invalid_hit == "version":
        ids[0] = DocumentFactory(
            owner=user,
            root_document=documents[0],
            version_index=1,
        ).pk
    else:
        ids[0] = ids[1]

    def respond(query, **kwargs):
        return SearchResponse(
            results=[
                SearchHit(document_id=pk, snippet="private snippet") for pk in ids
            ],
            pagination=SearchResultPagination(**query.pagination.model_dump(), total=5),
        )

    remote.side_effect = respond
    response = api.post(
        "/api/documents/selection_data/",
        {"all": True, "filters": {"query": QUERY}},
        format="json",
    )
    assert response.status_code == 502
    assert "private snippet" not in str(response.data)
    assert "selected_tags" not in response.data


@pytest.mark.parametrize("failure", [SearchTimeoutError(), SearchScopeViolationError()])
def test_bulk_failure_never_executes_operation(api, documents, remote, failure):
    remote.side_effect = failure
    with mock.patch("documents.serialisers.bulk_edit.set_correspondent") as operation:
        operation.__name__ = "set_correspondent"
        response = api.post(
            "/api/documents/bulk_edit/",
            {
                "all": True,
                "filters": {"query": QUERY},
                "method": "set_correspondent",
                "parameters": {"correspondent": None},
            },
            format="json",
        )
    assert response.status_code in (502, 504)
    operation.assert_not_called()


def test_result_window_prevents_partial_bulk_operation(
    api,
    documents,
    remote,
    monkeypatch,
):
    monkeypatch.setattr("documents.search.remote.documents.MAX_RESULT_WINDOW", 2)
    with mock.patch("documents.serialisers.bulk_edit.set_correspondent") as operation:
        operation.__name__ = "set_correspondent"
        response = api.post(
            "/api/documents/bulk_edit/",
            {
                "all": True,
                "filters": {"query": QUERY},
                "method": "set_correspondent",
                "parameters": {"correspondent": None},
            },
            format="json",
        )
    assert response.status_code == 400
    assert response.data["detail"].code == "unsupported_search_selection"
    operation.assert_not_called()


@pytest.mark.parametrize(
    "filters",
    [
        {"query": QUERY, "unknown_rule": "bank"},
        {"query": QUERY, "allowed_document_ids": [1]},
        {"query": QUERY, "created__year": "bad"},
        {"query": 123},
        {"query": QUERY, "title_content": "bank" * 2000},
    ],
)
def test_invalid_selection_filters_fail_before_operation(api, remote, filters):
    response = api.post(
        "/api/documents/selection_data/",
        {"all": True, "filters": filters},
        format="json",
    )
    assert response.status_code == 400
    remote.assert_not_called()


def test_selection_cannot_search_without_global_view_permission(user, remote):
    other = UserFactory()
    DocumentFactory(owner=other, created=date(2026, 1, 1))
    with pytest.raises(ExternalSearchAPIError) as error:
        DocumentSelectionMixin()._resolve_document_ids(
            user=other,
            validated_data={"all": True, "filters": {"query": QUERY}},
        )
    assert error.value.status_code == 403
    remote.assert_not_called()


@pytest.mark.parametrize(
    "endpoint",
    ["/api/documents/selection_data/", "/api/documents/bulk_download/"],
)
def test_later_page_failure_does_not_return_partial_selection(
    api,
    user,
    remote,
    endpoint,
):
    DocumentFactory.create_batch(101, owner=user, created=date(2026, 1, 1))
    first_page = remote.side_effect

    def fail_second(query, **kwargs):
        if query.pagination.page == 2:
            raise SearchTimeoutError
        return first_page(query, **kwargs)

    remote.side_effect = fail_second
    response = api.post(
        endpoint,
        {"all": True, "filters": {"query": QUERY}},
        format="json",
    )
    assert response.status_code == 504


@pytest.mark.parametrize("endpoint", ["list", "selection"])
@pytest.mark.parametrize("authorized", [True, False])
def test_similarity_checks_seed_permission_and_never_uses_legacy(
    api,
    user,
    remote,
    endpoint,
    authorized,
):
    doc = DocumentFactory(owner=user if authorized else UserFactory())
    if endpoint == "list":
        response = api.get("/api/documents/", {"more_like_id": doc.pk})
    else:
        response = api.post(
            "/api/documents/selection_data/",
            {"all": True, "filters": {"more_like_id": doc.pk}},
            format="json",
        )
    assert response.status_code == (200 if authorized else 403)
    remote.assert_not_called()


def test_autocomplete_uses_authorized_search(api, remote, documents):
    response = api.get("/api/search/autocomplete/", {"term": "bank"})
    assert response.status_code == 200
    assert response.data == ["bank"]
    remote.assert_not_called()


def test_ai_fulltext_dependency_uses_search(user, documents):
    similar = _fulltext_similar_documents(documents[0], user, 3)
    assert len(similar) == 3
    assert documents[0].pk not in [row["document_id"] for row in similar]
    with mock.patch("paperless_ai.ai_classifier.AIConfig") as config:
        config.return_value.llm_embedding_backend = ""
        _, context = get_taxonomy_context(documents[0], user)
        assert isinstance(context, str)


def test_ai_suggestions_reports_similarity_contract_error(api, documents):
    with (
        mock.patch("documents.views.AIConfig") as config,
        mock.patch("documents.views.get_llm_output_language", return_value=None),
        mock.patch("documents.views.get_llm_suggestion_cache", return_value=None),
        mock.patch(
            "documents.views.get_ai_document_classification",
            side_effect=SearchSimilarityUnsupportedError,
        ),
    ):
        config.return_value.ai_enabled = True
        config.return_value.llm_backend = "test"
        config.return_value.llm_model = "test"
        config.return_value.llm_endpoint = ""
        response = api.get(f"/api/documents/{documents[0].pk}/ai_suggestions/")
    assert response.status_code == 400
    assert response.data["detail"].code == "SearchSimilarityUnsupportedError"


def test_empty_legacy_content_filter_remains_a_noop(api, remote):
    response = api.get(
        "/api/documents/",
        {"content__icontains": " ", "title_content": ""},
    )
    assert response.status_code == 200
    remote.assert_called_once()
    assert remote.call_args.args[0].ast.root.field == "document_id"


def test_selection_does_not_silently_ignore_unknown_rules(user):
    with pytest.raises(ValidationError, match="Unknown document selection filter"):
        DocumentSelectionMixin()._resolve_document_ids(
            user=user,
            validated_data={"all": True, "filters": {"unknown_filter": "value"}},
        )
