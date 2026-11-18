"""Public document search adaptation and externally paginated results.

SEARCH currently accepts analyzed OR text over title/content. Paperless simple
search requires infix AND matching and advanced search has a richer grammar and
field set. Only explicit ISO created-date queries can currently be translated
without changing their meaning. Keep this capability boundary explicit until
SEARCH implements the remaining public modes.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC
from datetime import date
from datetime import datetime
from datetime import time
from html import escape
from math import ceil
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

from django.core.paginator import InvalidPage
from django.core.paginator import Paginator
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.exceptions import APIException
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError

from documents.filters import PermittedObjectsFilter
from documents.search.remote.authorization import SearchAuthorizationScopeResolver
from documents.search.remote.authorization import validate_search_response
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchAuthorizationError
from documents.search.remote.exceptions import SearchConfigurationError
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchScopeContractError
from documents.search.remote.exceptions import SearchScopeResolutionError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchSimilarityUnsupportedError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.exceptions import SearchUserNotAuthenticatedError
from documents.search.remote.exceptions import SearchUserPermissionError
from documents.search.remote.schemas import SearchFilters
from documents.search.remote.schemas import SearchPagination
from documents.search.remote.schemas import SearchQuery
from documents.search.remote.schemas import SearchSort
from paperless.views import StandardPagination

if TYPE_CHECKING:
    from collections.abc import Mapping

    from django.contrib.auth.models import AnonymousUser
    from django.contrib.auth.models import User
    from django.db.models import QuerySet
    from rest_framework.request import Request

    from documents.filters import DocumentFilterSet
    from documents.models import Document
    from documents.search import SearchHit
    from documents.search.remote.client import SearchClient
    from documents.search.remote.exceptions import SearchServiceError
    from documents.search.remote.schemas import SearchAuthorizationScope
    from documents.search.remote.schemas import SearchHighlight
    from documents.search.remote.schemas import SearchResponse
    from documents.views import UnifiedSearchViewSet

logger = logging.getLogger("paperless.search.remote")

MAX_RESULT_WINDOW = 10_000
DOCUMENT_SEARCH_PARAMS = ("text", "title_search", "query", "more_like_id")
DOCUMENT_TEXT_FILTERS = (
    "title_content",
    "content__icontains",
    "content__istartswith",
    "content__iendswith",
    "content__iexact",
    "search",
)
_DATE = r"\d{4}-\d{2}-\d{2}"
_CREATED_QUERY = re.compile(
    rf"created:(?:({_DATE})|\[({_DATE})\s+(?:TO|to)\s+({_DATE})\])",
)
_SORT_FIELDS: dict[
    str,
    Literal["relevance", "document_id", "created_at", "modified_at"],
] = {
    "score": "relevance",
    "id": "document_id",
    "created": "created_at",
    "modified": "modified_at",
}


class ExternalSearchAPIError(APIException):
    def __init__(self, status_code: int, detail: str, code: str) -> None:
        self.status_code = status_code
        super().__init__(detail=detail, code=code)


def search_api_error(error: SearchServiceError) -> ExternalSearchAPIError:
    """Map operational categories without exposing remote bodies or credentials."""
    logger.warning("Document search category=%s", type(error).__name__)
    failures = (
        (SearchUserNotAuthenticatedError, 401, "Search requires authentication."),
        (SearchUserPermissionError, 403, "Document viewing permission is required."),
        (SearchScopeContractError, 503, "Search scope cannot be represented."),
        (SearchScopeResolutionError, 503, "Search authorization is unavailable."),
        (SearchTimeoutError, 504, "Search Service timed out."),
        (SearchConnectionError, 503, "Search Service connection failed."),
        (SearchUnavailableError, 503, "Search Service is unavailable."),
        (SearchAuthenticationError, 502, "Search Service authentication failed."),
        (SearchAuthorizationError, 502, "Search Service authorization failed."),
        (
            SearchSimilarityUnsupportedError,
            400,
            "SEARCH does not support textual document similarity.",
        ),
        (SearchContractError, 400, "Search Service rejected the query."),
        (
            SearchScopeViolationError,
            502,
            "Search results violate document access constraints.",
        ),
        (SearchResponseError, 502, "Search Service returned an incompatible response."),
        (SearchConfigurationError, 503, "Search Service configuration is unavailable."),
    )
    for error_type, status_code, detail in failures:
        if isinstance(error, error_type):
            return ExternalSearchAPIError(status_code, detail, error_type.__name__)
    return ExternalSearchAPIError(
        502,
        "Search Service request failed.",
        "search_failed",
    )


def _created_filters(raw: str) -> SearchFilters:
    if len(raw) > 4096:
        raise ValidationError({"query": ["Search query exceeds 4096 characters."]})
    match = _CREATED_QUERY.fullmatch(raw.strip())
    if match is None:
        raise ValidationError(
            {
                "query": [
                    (
                        "SEARCH does not support the public advanced text syntax. "
                        "Supported queries are created:YYYY-MM-DD and "
                        "created:[YYYY-MM-DD TO YYYY-MM-DD]."
                    ),
                ],
            },
            code="unsupported_search_mode",
        )
    exact, lower, upper = match.groups()
    try:
        start = date.fromisoformat(exact or lower)
        end = date.fromisoformat(exact or upper)
    except ValueError:
        raise ValidationError({"query": ["Invalid created date."]}) from None
    if start > end:
        raise ValidationError({"query": ["Invalid created date range."]})
    return SearchFilters(
        created_at_from=datetime.combine(start, time.min, UTC),
        created_at_to=datetime.combine(end, time(23, 59, 59, 999000), UTC),
    )


def unsupported_document_search(
    feature: str,
    *,
    code: str = "unsupported_search_mode",
) -> None:
    raise ValidationError(
        {feature: [f"SEARCH cannot preserve the public {feature} search semantics."]},
        code=code,
    )


def validate_document_text_filters(params: Mapping[str, Any]) -> None:
    """Retain explicit failures for persisted substring and DRF text filters."""
    for name in DOCUMENT_TEXT_FILTERS:
        value = params.get(name)
        if value is not None and str(value).strip():
            unsupported_document_search(name, code="unsupported_search_filter")


def translate_document_query(params: Mapping[str, Any]) -> SearchFilters:
    active = [name for name in DOCUMENT_SEARCH_PARAMS if name in params]
    if len(active) != 1:
        raise ValidationError(
            {
                "detail": "Specify only one of text, title_search, query, or more_like_id.",
            },
        )
    mode = active[0]
    if mode != "query":
        unsupported_document_search(mode)
    raw = params[mode]
    if not isinstance(raw, str):
        raise ValidationError({mode: ["Search query must be a string."]})
    return _created_filters(raw)


def document_search_sort(request: Request) -> SearchSort:
    ordering = request.query_params.get("ordering", "")
    if not ordering:
        return SearchSort()
    field = _SORT_FIELDS.get(ordering.removeprefix("-"))
    if field is None:
        raise ValidationError(
            {"ordering": ["SEARCH supports score, id, created and modified ordering."]},
            code="unsupported_search_ordering",
        )
    return SearchSort(
        field=field,
        direction="desc" if ordering.startswith("-") else "asc",
    )


@dataclass(frozen=True)
class DocumentSearchPlan:
    query: SearchQuery
    documents: QuerySet[Document]
    last_page: bool


def build_document_search(
    request: Request,
    view: UnifiedSearchViewSet,
    paginator: ExternalSearchPagination,
) -> DocumentSearchPlan:
    sort = document_search_sort(request)
    pagination, last_page = paginator.search_pagination(request)
    backend = DjangoFilterBackend()
    filterset = backend.get_filterset(request, view.get_queryset(), view)
    filterset.queryset = PermittedObjectsFilter().filter_queryset(
        request,
        filterset.queryset,
        view,
    )
    return build_filtered_document_search(
        request.query_params,
        filterset,
        sort=sort,
        pagination=pagination,
        last_page=last_page,
    )


def build_filtered_document_search(
    params: Mapping[str, Any],
    filterset: DocumentFilterSet,
    *,
    sort: SearchSort,
    pagination: SearchPagination,
    last_page: bool = False,
) -> DocumentSearchPlan:
    """Share public query translation and relational predicates with selection."""
    filters = translate_document_query(params)
    validate_document_text_filters(params)
    if not filterset.is_valid():
        raise ValidationError(filterset.errors)
    documents = filterset.qs
    cleaned = filterset.form.cleaned_data
    translated = {}
    for public, remote in (
        ("correspondent__id", "correspondent_ids"),
        ("document_type__id", "document_type_ids"),
        ("tags__id", "tag_ids"),
    ):
        value = cleaned.get(public)
        if value is not None and 1 <= value <= 2**63 - 1:
            translated[remote] = [int(value)]
        elif public != "tags__id":
            selected = cleaned.get(f"{public}__in") or []
            translated[remote] = [int(pk) for pk in selected if 1 <= pk <= 2**63 - 1]
    # ObjectFilter deliberately ignores malformed CSV values. Match that
    # behavior and transmit only parsed IDs, never the raw browser string.
    try:
        all_tags = [int(pk) for pk in (cleaned.get("tags__id__all") or "").split(",")]
    except ValueError:
        all_tags = []
    tag_ids = [
        *translated.get("tag_ids", []),
        *(pk for pk in all_tags if 0 < pk <= 2**63 - 1),
    ]
    translated["tag_ids"] = list(dict.fromkeys(tag_ids))
    # Remaining predicates, including OR-tag filters, exclusions and custom fields,
    # are represented exactly by the allowlist.
    filters = SearchFilters(**{**filters.model_dump(), **translated})
    assert filters.created_at_from is not None
    assert filters.created_at_to is not None
    documents = documents.filter(
        created__gte=filters.created_at_from.date(),
        created__lte=filters.created_at_to.date(),
    )
    return DocumentSearchPlan(
        query=SearchQuery(query="", filters=filters, sort=sort, pagination=pagination),
        documents=documents,
        last_page=last_page,
    )


class ExternalSearchPagination(StandardPagination):
    """Reuse DRF links and versioned response fields for an already-fetched page."""

    def search_pagination(self, request: Request) -> tuple[SearchPagination, bool]:
        self.request = request
        page_size = self.get_page_size(request) or self.page_size
        if page_size > 100:
            raise ValidationError(
                {"page_size": ["SEARCH supports at most 100 results per page."]},
            )
        raw_page = request.query_params.get(self.page_query_param, "1")
        last_page = raw_page in self.last_page_strings
        try:
            page = 1 if last_page else int(raw_page)
        except ValueError:
            raise NotFound(self.invalid_page_message) from None
        if page < 1:
            raise NotFound(self.invalid_page_message)
        if page * page_size > MAX_RESULT_WINDOW:
            raise ValidationError({"page": ["SEARCH supports a 10000-result window."]})
        return SearchPagination(page=page, page_size=page_size), last_page

    def set_result(
        self,
        response: SearchResponse,
        documents: list[Document],
        all_ids: list[int] | None,
    ) -> None:
        pagination = response.pagination
        # A range carries only the remote count. Page.object_list is replaced
        # with the hydrated page, so neither hits nor documents are sliced twice.
        paginator = Paginator(range(pagination.total), pagination.page_size)
        try:
            self.page = paginator.page(pagination.page)
        except InvalidPage:
            raise NotFound(self.invalid_page_message) from None
        self.page.object_list = documents
        self._all_ids = all_ids
        self.display_page_controls = (
            paginator.num_pages > 1 and self.template is not None
        )

    def get_all_result_ids(self) -> list[int]:
        return self._all_ids or []


@dataclass(frozen=True)
class DocumentSearchPage:
    response: SearchResponse
    scope: SearchAuthorizationScope
    all_ids: list[int] | None


def execute_document_search(
    user: User | AnonymousUser | None,
    plan: DocumentSearchPlan,
    *,
    client: SearchClient,
    include_all_ids: bool,
    request_id: str | None = None,
) -> DocumentSearchPage:
    scope = SearchAuthorizationScopeResolver().resolve(user, documents=plan.documents)

    def execute(query: SearchQuery) -> SearchResponse:
        correlation = {"request_id": request_id} if request_id is not None else {}
        response = client.search_documents(query, scope=scope, **correlation)
        if (
            response.pagination.page != query.pagination.page
            or response.pagination.page_size != query.pagination.page_size
        ):
            raise SearchResponseError("Search pagination does not match the request.")
        return validate_search_response(user, scope, response, documents=plan.documents)

    query = plan.query
    response = execute(query)
    total = response.pagination.total
    if plan.last_page:
        last = max(1, ceil(total / query.pagination.page_size))
        if last * query.pagination.page_size > MAX_RESULT_WINDOW:
            raise ValidationError({"page": ["SEARCH supports a 10000-result window."]})
        if last != query.pagination.page:
            query = SearchQuery(
                **{
                    **query.model_dump(),
                    "pagination": SearchPagination(
                        page=last,
                        page_size=query.pagination.page_size,
                    ),
                },
            )
            response = execute(query)
            if response.pagination.total != total:
                raise SearchResponseError("Search results changed during pagination.")
    if response.pagination.page > max(1, ceil(total / query.pagination.page_size)):
        raise NotFound("Invalid page.")

    all_ids = None
    if include_all_ids:
        if total > MAX_RESULT_WINDOW:
            raise ValidationError(
                {
                    "detail": "SEARCH cannot return all matching IDs beyond its 10000-result window.",
                },
                code="unsupported_search_selection",
            )
        if total == len(response.results):
            all_ids = [hit.document_id for hit in response.results]
        else:
            all_ids = []
            for page in range(1, ceil(total / 100) + 1):
                pagination = SearchPagination(page=page, page_size=100)
                batch = (
                    response
                    if pagination == query.pagination
                    else execute(
                        SearchQuery(**{**query.model_dump(), "pagination": pagination}),
                    )
                )
                if batch.pagination.total != total:
                    raise SearchResponseError(
                        "Search results changed during pagination.",
                    )
                all_ids.extend(hit.document_id for hit in batch.results)
            offset = (response.pagination.page - 1) * response.pagination.page_size
            if (
                len(all_ids) != total
                or len(set(all_ids)) != total
                or all_ids[offset : offset + len(response.results)]
                != [hit.document_id for hit in response.results]
            ):
                raise SearchResponseError(
                    "Inconsistent Search Service result ordering.",
                )
    return DocumentSearchPage(response=response, scope=scope, all_ids=all_ids)


def _highlight_html(highlight: SearchHighlight) -> str:
    # Spans refer to untrusted plain text. Merge overlaps before escaping each
    # fragment and adding the same <b> markup used by the legacy serializer.
    ranges: list[tuple[int, int]] = []
    for span in sorted(highlight.spans, key=lambda span: (span.start, span.end)):
        if ranges and span.start <= ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], span.end))
        else:
            ranges.append((span.start, span.end))
    parts: list[str] = []
    cursor = 0
    for start, end in ranges:
        parts.extend(
            (
                escape(highlight.fragment[cursor:start]),
                "<b>",
                escape(highlight.fragment[start:end]),
                "</b>",
            ),
        )
        cursor = end
    parts.append(escape(highlight.fragment[cursor:]))
    return "".join(parts)


def document_search_hits(response: SearchResponse) -> list[SearchHit]:
    offset = (response.pagination.page - 1) * response.pagination.page_size
    return [
        {
            "id": hit.document_id,
            "score": hit.score if hit.score is not None else 0.0,
            "rank": offset + index + 1,
            "highlights": {
                "content": " … ".join(
                    _highlight_html(highlight)
                    for highlight in hit.highlights
                    if highlight.field == "content"
                ),
            },
        }
        for index, hit in enumerate(response.results)
    ]
