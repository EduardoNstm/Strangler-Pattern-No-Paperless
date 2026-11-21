"""Legacy behavior that a future SEARCH query contract must preserve."""

import json
from datetime import UTC
from datetime import date
from datetime import datetime
from urllib.parse import parse_qs
from urllib.parse import urlparse

import pytest

from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.search import get_backend
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_document
from documents.views import DocumentSelectionMixin
from paperless_testing.factories import CorrespondentFactory
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import DocumentTypeFactory
from paperless_testing.factories import TagFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def configuration(settings, paperless_dirs):
    settings.SEARCH_MODE = "legacy"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED = True
    settings.SEARCH_LANGUAGE = None
    settings.ADVANCED_FUZZY_SEARCH_THRESHOLD = None


@pytest.mark.parametrize("version", [9, 10])
@pytest.mark.parametrize(
    "ordering",
    ["-created", "title", "custom_field_", "id,-created"],
)
def test_compound_query_relational_custom_filters_sort_pages_and_selection(
    rest_api_client,
    version,
    ordering,
):
    user = UserFactory()
    grant_global(user, "view_document")
    correspondent = CorrespondentFactory()
    tag = TagFactory()
    field = CustomField.objects.create(
        name="Priority",
        data_type=CustomField.FieldDataType.INT,
    )
    documents = [
        DocumentFactory(
            owner=user,
            title=title,
            content="bank payment",
            created=date(2026, 1, index),
            correspondent=correspondent,
        )
        for index, title in enumerate(
            ("Zulu invoice", "Alpha invoice", "Beta invoice"),
            1,
        )
    ]
    # Hidden documents match every predicate. Permission checks must remove
    # them before totals, selection and pagination become public.
    hidden = DocumentFactory(
        owner=UserFactory(),
        title="Hidden invoice",
        content="bank payment",
        correspondent=correspondent,
    )
    wrong_relation = DocumentFactory(
        owner=user,
        title="Wrong invoice",
        content="bank payment",
    )
    for document, priority in zip(
        [*documents, hidden, wrong_relation],
        [2, 3, 1, 10, 10],
        strict=True,
    ):
        document.tags.add(tag)
        CustomFieldInstance.objects.create(
            document=document,
            field=field,
            value_int=priority,
        )
        get_backend().add_or_update(document)
    if ordering == "custom_field_":
        ordering += str(field.pk)
    params = {
        "query": "content:bank AND (title:invoice OR content:transfer) AND NOT content:refund",
        "correspondent__id": correspondent.pk,
        "tags__id__all": str(tag.pk),
        "custom_field_query": json.dumps(
            ["AND", [[field.pk, "gte", 2], [field.pk, "lt", 5]]],
        ),
        "ordering": ordering,
        "page_size": 1,
        "include_selection_data": "true",
        "fields": "id,title",
    }
    expected = documents[1::-1] if ordering in {"-created", "title"} else documents[:2]
    rest_api_client.force_authenticate(user)
    rest_api_client.credentials(HTTP_ACCEPT=f"application/json; version={version}")
    response = rest_api_client.get("/api/documents/", params)
    assert response.status_code == 200
    assert response.data["count"] == 2
    assert [row["id"] for row in response.data["results"]] == [expected[0].pk]
    assert response.data["results"][0]["__search_hit__"]["rank"] == 1
    assert response.data["corrected_query"] is None
    assert response.data["previous"] is None
    link = parse_qs(urlparse(response.data["next"]).query)
    assert link["query"] == [params["query"]]
    assert link["custom_field_query"] == [params["custom_field_query"]]
    assert link["page"] == ["2"]
    if version == 9:
        assert list(response.data["all"]) == [document.pk for document in expected]
    else:
        assert "all" not in response.data
    second = rest_api_client.get("/api/documents/", {**params, "page": 2})
    assert second.status_code == 200
    assert [row["id"] for row in second.data["results"]] == [expected[1].pk]
    assert second.data["results"][0]["__search_hit__"]["rank"] == 2
    assert second.data["next"] is None
    selection = DocumentSelectionMixin()._resolve_document_ids(
        user=user,
        validated_data={"all": True, "filters": params},
    )
    assert set(selection) == {document.pk for document in documents[:2]}


@pytest.mark.parametrize(
    "mode,value,expected",
    [
        ("text", "ank voice", {0}),
        ("title_search", "ank", {1}),
        ("query", 'content:"bank payment"', {0}),
        ("query", "title:bank OR content:bank", {0, 1}),
        ("query", "content:bank AND NOT title:bank", {0}),
    ],
)
def test_public_modes_keep_their_distinct_matching_rules(
    rest_api_client,
    mode,
    value,
    expected,
):
    user = UserFactory()
    grant_global(user, "view_document")
    documents = [
        DocumentFactory(owner=user, title="invoice", content="bank payment"),
        DocumentFactory(owner=user, title="bank", content="other content"),
    ]
    for document in documents:
        get_backend().add_or_update(document)
    rest_api_client.force_authenticate(user)
    response = rest_api_client.get("/api/documents/", {mode: value})
    assert response.status_code == 200
    assert {row["id"] for row in response.data["results"]} == {
        documents[i].pk for i in expected
    }


def test_existing_ingestion_projection_uses_root_metadata_and_effective_content():
    root = DocumentFactory(
        title="Root metadata",
        content="obsolete OCR",
        correspondent=CorrespondentFactory(),
        document_type=DocumentTypeFactory(),
        owner=UserFactory(),
        created=date(2026, 1, 3),
    )
    tags = TagFactory.create_batch(2)
    root.tags.set(tags)
    child = DocumentFactory(
        root_document=root,
        version_index=1,
        title="Version metadata",
        content="effective OCR",
        owner=UserFactory(),
        created=date(2026, 5, 7),
    )
    indexed = get_search_document(root.pk)
    assert indexed is not None
    payload = document_to_search_payload(indexed, source_version=17)
    assert payload == document_to_search_payload(child, source_version=17)
    assert payload.title == root.title
    assert payload.content == "effective OCR"
    assert payload.owner_id == root.owner_id
    assert payload.correspondent_id == root.correspondent_id
    assert payload.document_type_id == root.document_type_id
    assert payload.tag_ids == sorted(tag.pk for tag in tags)
    assert payload.created_at == datetime(2026, 1, 3, tzinfo=UTC)
    assert payload.modified_at == root.modified
    assert payload.source_version == 17
    # No query AST/mode or invented index metadata is added to ingestion 1.0.
    assert set(payload.model_dump()) == {
        "title",
        "content",
        "created_at",
        "modified_at",
        "correspondent_id",
        "document_type_id",
        "tag_ids",
        "owner_id",
        "source_version",
        "public_metadata",
    }
