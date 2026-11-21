"""Bounded, synchronous comparisons using the existing authorized adapter."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from typing import TYPE_CHECKING
from typing import Any

from django.conf import settings
from rest_framework.exceptions import ValidationError

from documents.search.remote.client import SearchClient
from documents.search.remote.config import SearchServiceConfig
from documents.search.remote.documents import execute_document_search
from documents.search.routing import SearchSnapshot

if TYPE_CHECKING:
    from collections.abc import Mapping

    from django.contrib.auth.models import AnonymousUser
    from django.contrib.auth.models import User
    from rest_framework.request import Request
    from rest_framework.response import Response

    from documents.filters import DocumentFilterSet
    from documents.search.remote.documents import DocumentSearchPlan
    from documents.views import UnifiedSearchViewSet


def shadow_config():
    return replace(
        SearchServiceConfig.from_settings(),
        connect_timeout=settings.SEARCH_SHADOW_CONNECT_TIMEOUT,
        read_timeout=settings.SEARCH_SHADOW_TIMEOUT,
        operation_timeout=settings.SEARCH_SHADOW_TIMEOUT,
    )


def compare_autocomplete(user, term, limit, response, request_id):
    from documents.search.remote.consumers import autocomplete

    suggestions = autocomplete(user, term, limit, config=shadow_config())

    def snapshot(values):
        # No text or persistent text digests are emitted by the comparison.
        return SearchSnapshot(
            total=len(values),
            ids=tuple(
                int.from_bytes(sha256(value.encode()).digest()) for value in values
            ),
            page_size=limit,
        )

    return snapshot(response.data), snapshot(suggestions), True


def compare_global_documents(user, text, documents, limit, request_id):
    from documents.search.remote.consumers import global_documents

    remote = global_documents(user, text, limit, config=shadow_config())

    def snapshot(values):
        return SearchSnapshot(
            total=len(values),
            ids=tuple(document.pk for document in values),
            page_size=limit,
        )

    return snapshot(documents), snapshot(remote), True


def compare_plan(
    user: User | AnonymousUser | None,
    plan: DocumentSearchPlan,
    legacy: SearchSnapshot,
    request_id: str,
    *,
    relevance: bool = False,
) -> tuple[SearchSnapshot, SearchSnapshot, bool]:
    # One remote page per sampled consumer. "last" may require a second fetch.
    if plan.last_page:
        raise ValidationError(code="unsupported_shadow_pagination")
    config = shadow_config()
    with SearchClient(config) as client:
        result = execute_document_search(
            user,
            plan,
            client=client,
            include_all_ids=False,
            request_id=request_id,
        )
    response = result.response
    return (
        legacy,
        SearchSnapshot(
            total=response.pagination.total,
            ids=tuple(hit.document_id for hit in response.results),
            page=response.pagination.page,
            page_size=response.pagination.page_size,
        ),
        relevance,
    )


def compare_document_response(
    request: Request,
    view: UnifiedSearchViewSet,
    response: Response,
    request_id: str,
) -> tuple[SearchSnapshot, SearchSnapshot, bool]:
    from documents.search.remote.documents import ExternalSearchPagination
    from documents.search.remote.documents import build_document_search

    plan = build_document_search(request, view, ExternalSearchPagination())
    legacy = SearchSnapshot(
        total=response.data["count"],
        ids=tuple(hit["id"] for hit in response.data["results"]),
        page=plan.query.pagination.page,
        page_size=plan.query.pagination.page_size,
    )
    return compare_plan(
        request.user,
        plan,
        legacy,
        request_id,
        relevance=plan.query.sort.field == "relevance",
    )


def compare_selection(
    user: User,
    filters: Mapping[str, Any],
    filterset: DocumentFilterSet,
    ids: list[int],
    request_id: str,
) -> tuple[SearchSnapshot, SearchSnapshot, bool]:
    from documents.search.remote.documents import build_filtered_document_search
    from documents.search.remote.schemas import SearchPagination
    from documents.search.remote.schemas import SearchSort

    ordered_ids = sorted(ids)
    plan = build_filtered_document_search(
        filters,
        filterset,
        sort=SearchSort(field="document_id", direction="asc"),
        pagination=SearchPagination(page_size=100),
    )
    return compare_plan(
        user,
        plan,
        SearchSnapshot(total=len(ids), ids=tuple(ordered_ids[:100])),
        request_id,
    )


def unsupported_comparison(
    _result: Any,
    _request_id: str,
) -> tuple[SearchSnapshot, SearchSnapshot, bool]:
    raise ValidationError(code="unsupported_shadow_consumer")
