"""Compose text, metadata, authorization and sorting in a single engine query."""

from copy import deepcopy
from datetime import UTC
from math import ceil
from typing import Any

from search_service.application.search import validate_result_window
from search_service.contracts import SearchFilters, SearchRequest, SearchSort
from search_service.infrastructure.opensearch.highlights import (
    DEFAULT_HIGHLIGHT_OPTIONS,
    HighlightOptions,
    build_highlight_query,
)
from search_service.infrastructure.opensearch.schema import ACTIVE_FILTER


def build_metadata_filters(filters: SearchFilters) -> list[dict[str, Any]]:
    conditions: list[dict[str, Any]] = []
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
    if request.query.strip():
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
    body = {
        "query": {"bool": query},
        "from": (request.pagination.page - 1) * request.pagination.page_size,
        "size": request.pagination.page_size,
        "sort": build_sort(request.sort),
        "track_scores": True,
        "track_total_hits": True,
        "_source": ["document_id"],
        "timeout": f"{ceil(timeout_seconds * 1000)}ms",
    }
    if request.query.strip():
        body["highlight"] = build_highlight_query(query["must"][0], highlight_options)
    return body
