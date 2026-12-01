"""Compose text, metadata, authorization and sorting in a single engine query."""

from copy import deepcopy
from datetime import UTC
from math import ceil
from typing import Any

from search_service.application.search import validate_result_window
from search_service.contracts import SearchFilters, SearchRequest, SearchSort
from search_service.errors import InvalidSearchQuery
from search_service.infrastructure.opensearch.highlights import (
    DEFAULT_HIGHLIGHT_OPTIONS,
    HighlightOptions,
    build_highlight_query,
)
from search_service.infrastructure.opensearch.schema import ACTIVE_FILTER


def build_metadata_filters(filters: SearchFilters) -> list[dict[str, Any]]:
    conditions: list[dict[str, Any]] = []
    for predicate in filters.text:
        literal = "".join("\\" + c if c in "\\*?" else c for c in predicate.value.upper())
        pattern = {
            "icontains": "*" + literal + "*",
            "istartswith": literal + "*",
            "iendswith": "*" + literal,
            "iexact": literal,
        }[predicate.lookup]
        conditions.append(
            {
                "bool": {
                    "should": [
                        {"wildcard": {"raw_search." + field: {"value": pattern}}}
                        for field in predicate.fields
                    ],
                    "minimum_should_match": 1,
                }
            }
        )
    for custom in filters.custom_fields:
        path = f"typed_custom_fields.{custom.data_type}"
        value_query = (
            {"exists": {"field": path}}
            if custom.operator == "exists"
            else {"term": {path: custom.value}}
            if custom.operator == "eq"
            else {"range": {path: {custom.operator: custom.value}}}
        )
        conditions.append(
            {
                "nested": {
                    "path": "typed_custom_fields",
                    "query": {
                        "bool": {
                            "filter": [
                                {"term": {"typed_custom_fields.field_id": custom.field_id}},
                                value_query,
                            ]
                        }
                    },
                }
            }
        )
    for field, values in (
        ("correspondent_id", filters.correspondent_ids),
        ("document_type_id", filters.document_type_ids),
    ):
        if values:
            conditions.append({"terms": {field: list(dict.fromkeys(values))}})
    # All selected tags are required. Repeated IDs do not add clauses.
    conditions.extend({"term": {"tag_ids": tag_id}} for tag_id in dict.fromkeys(filters.tag_ids))
    bounds = {
        operator: value.astimezone(UTC).isoformat(timespec="microseconds")
        for operator, value in (("gte", filters.created_at_from), ("lte", filters.created_at_to))
        if value is not None
    }
    if bounds:
        conditions.append({"range": {"created_at": bounds}})
    return conditions


def build_sort(sort: SearchSort) -> list[dict[str, Any]]:
    field = {
        "relevance": "_score",
        "document_id": "document_id",
        "title": "title.sort",
        "created_at": "created_at",
        "modified_at": "modified_at",
    }[sort.field]
    ordering: list[dict[str, Any]] = [{field: {"order": sort.direction, "missing": "_last"}}]
    if field == "_score":
        ordering = [{field: sort.direction}]
    if field != "document_id":
        ordering.append({"document_id": "asc"})
    return ordering


def build_text_query(
    request: SearchRequest,
    *,
    timeout_seconds: float,
    highlight_options: HighlightOptions = DEFAULT_HIGHLIGHT_OPTIONS,
    public_query: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_result_window(request.pagination)
    allowed_ids = request.authorization_scope.allowed_document_ids
    conditions = build_metadata_filters(request.filters)
    conditions.append(deepcopy(ACTIVE_FILTER))
    conditions.append(
        {"terms": {"document_id": list(dict.fromkeys(allowed_ids))}}
        if allowed_ids
        else {"match_none": {}}
    )
    query: dict[str, Any] = {"filter": conditions}
    if request.mode != "lexical":
        if public_query is None and (request.query.strip() or request.mode == "advanced"):
            raise InvalidSearchQuery("A public query must be compiled before execution.")
        if public_query is not None:
            query["must"] = [public_query]
    elif request.query.strip():
        query["must"] = [
            {
                "multi_match": {
                    "query": request.query,
                    "fields": ["title^2", "content"],
                    "type": "most_fields",
                    "operator": "or",
                    "zero_terms_query": "none",
                }
            }
        ]
    body: dict[str, Any] = {
        "query": {"bool": query},
        "from": (request.pagination.page - 1) * request.pagination.page_size,
        "size": request.pagination.page_size,
        "sort": build_sort(request.sort),
        "track_scores": True,
        "track_total_hits": True,
        "_source": ["document_id"],
        "timeout": f"{ceil(timeout_seconds * 1000)}ms",
    }
    if request.query.strip() and request.mode == "lexical":
        body["highlight"] = build_highlight_query(query["must"][0], highlight_options)
    elif request.mode != "lexical" and public_query is not None:
        body["highlight"] = build_highlight_query(public_query, highlight_options)
        body["highlight"]["require_field_match"] = False
        if request.mode == "title":
            body["highlight"]["fields"] = {"title": {"number_of_fragments": 1}}
    return body
