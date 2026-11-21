"""Text filters must execute remotely, before authorization-aware pagination."""

import pytest

from documents.filters import DocumentFilterSet
from documents.models import Document
from documents.search.remote.documents import build_filtered_document_search
from documents.search.remote.documents import translate_document_query
from documents.search.remote.schemas import SearchPagination
from documents.search.remote.schemas import SearchSort


@pytest.mark.parametrize(
    "name,fields,lookup",
    [
        ("title_content", ["title", "content"], "icontains"),
        ("content__icontains", ["content"], "icontains"),
        ("content__istartswith", ["content"], "istartswith"),
        ("content__iendswith", ["content"], "iendswith"),
        ("content__iexact", ["content"], "iexact"),
    ],
)
def test_text_filters_preserve_literals(name, fields, lookup):
    query = translate_document_query({name: "ação *?"})
    assert len(query.filters.text) == 1
    assert query.filters.text[0].model_dump() == {
        "fields": fields,
        "lookup": lookup,
        "value": "ação *?",
    }


def test_drf_search_quotes_and_multiple_terms_keep_and_or_semantics():
    query = translate_document_query({"search": 'bank "monthly payment"'})
    assert [item.value for item in query.filters.text] == ["bank", "monthly payment"]
    assert all(
        item.fields == ["title", "correspondent", "content"]
        for item in query.filters.text
    )


@pytest.mark.django_db
def test_sql_allowlist_does_not_filter_effective_content():
    params = {"content__icontains": "literal phrase", "title_content": "other"}
    plan = build_filtered_document_search(
        params,
        DocumentFilterSet(params, queryset=Document.objects.all()),
        sort=SearchSort(),
        pagination=SearchPagination(),
    )
    assert len(plan.query.filters.text) == 2
    assert "LIKE" not in str(plan.documents.query).upper()


def test_too_many_drf_terms_are_rejected():
    from rest_framework.exceptions import ValidationError

    with pytest.raises(ValidationError):
        translate_document_query(
            {"search": " ".join("word" + str(i) for i in range(33))},
        )


def test_advanced_fuzzy_configuration_is_not_silently_ignored(settings):
    from rest_framework.exceptions import ValidationError

    settings.ADVANCED_FUZZY_SEARCH_THRESHOLD = 0.5
    with pytest.raises(ValidationError, match="legacy search backend"):
        translate_document_query({"query": "misspeled"})
    # Literal/simple search has no automatic advanced fuzzy expansion.
    assert translate_document_query({"text": "misspeled"}).mode == "simple"
