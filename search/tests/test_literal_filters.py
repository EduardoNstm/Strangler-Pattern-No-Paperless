from typing import Any

import pytest
from pydantic import ValidationError

from search_service.application.projections import document_projection
from search_service.contracts import IndexDocumentRequest, SearchFilters, TextPredicate
from search_service.infrastructure.opensearch.query import build_metadata_filters


@pytest.mark.parametrize(
    "lookup,pattern",
    [
        ("icontains", "*AÇÃO \\*\\?\\\\*"),
        ("istartswith", "AÇÃO \\*\\?\\\\*"),
        ("iendswith", "*AÇÃO \\*\\?\\\\"),
        ("iexact", "AÇÃO \\*\\?\\\\"),
    ],
)
def test_literal_filters_escape_wildcards_and_preserve_word_boundaries(
    lookup: str, pattern: str
) -> None:
    filters = SearchFilters.model_validate(
        {"text": [{"fields": ["title", "content"], "lookup": lookup, "value": "ação *?\\"}]}
    )
    assert build_metadata_filters(filters) == [
        {
            "bool": {
                "should": [
                    {"wildcard": {"raw_search." + field: {"value": pattern}}}
                    for field in ("title", "content")
                ],
                "minimum_should_match": 1,
            }
        }
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"fields": ["owner_id"]},
        {"fields": ["title", "title"]},
        {"fields": []},
        {"value": ""},
        {"value": "a" * 4097},
        {"value": "\ud800"},
        {"lookup": "regex"},
    ],
)
def test_invalid_literals_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TextPredicate.model_validate({"fields": ["content"], "value": "valid", **changes})


def test_long_ocr_is_projected_without_keyword_truncation(document_payload: dict[str, Any]) -> None:
    text = ("ação 日本語 " * 10000) + " literal *?"
    document = IndexDocumentRequest.model_validate({**document_payload, "content": text})
    projection = document_projection(1, document)
    assert projection["raw_search"]["content"] == text.upper()
