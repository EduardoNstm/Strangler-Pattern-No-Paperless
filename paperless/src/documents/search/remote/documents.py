"""Public query translation, authorized external execution and pagination."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from html import escape
from math import ceil
from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

from django.core.paginator import InvalidPage
from django.core.paginator import Paginator
from django_filters.rest_framework import DjangoFilterBackend
from pydantic import ValidationError as PayloadValidationError
from rest_framework.exceptions import APIException
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError
from rest_framework.filters import SearchFilter

from documents.filters import PermittedObjectsFilter
from documents.search._errors import SearchQueryError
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
from documents.search.remote.translator import public_query_ast
from documents.search.remote.wire import TextPredicate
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
_SORT_FIELDS: dict[
    str,
    Literal["relevance", "document_id", "created_at", "modified_at"],
] = {
    "score": "relevance",
    "id": "document_id",
    "title": "title",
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
    """Validate literals without applying document text predicates in SQL."""
    for name in DOCUMENT_TEXT_FILTERS:
        value = params.get(name)
        if value is not None and (
            not isinstance(value, str)
            or len(value) > 4096
            or any(0xD800 <= ord(c) <= 0xDFFF for c in value)
        ):
            raise ValidationError(
                {name: ["Invalid text filter; maximum length is 4096."]},
            )


def translate_document_query(params: Mapping[str, Any]) -> SearchQuery:
    validate_document_text_filters(params)
    query = _translate_document_query(params)
    predicates = []
    for name in DOCUMENT_TEXT_FILTERS:
        value = (params.get(name) or "").strip()
        if not value or name == "search":
            continue
        predicates.append(
            TextPredicate(
                fields=["title", "content"] if name == "title_content" else ["content"],
                lookup="icontains"
                if name == "title_content"
                else name.split("__", 1)[1],
                value=value,
            ),
        )
    terms = SearchFilter().get_search_terms(SimpleNamespace(query_params=params))
    if len(terms) + len(predicates) > 32:
        raise ValidationError(
            {"search": ["At most 32 literal predicates are supported."]},
        )
    predicates.extend(
        TextPredicate(fields=["title", "correspondent", "content"], value=term)
        for term in terms
    )
    return query.model_copy(
        update={"filters": query.filters.model_copy(update={"text": predicates})},
    )


def _translate_document_query(params: Mapping[str, Any]) -> SearchQuery:
    active = [name for name in DOCUMENT_SEARCH_PARAMS if name in params]
    if len(active) > 1:
        raise ValidationError(
            {
                "detail": "Specify only one of text, title_search, query, or more_like_id.",
            },
        )
    if not active:
        return SearchQuery(
            query="",
            mode="advanced",
            ast={"version": 1, "root": {"op": "exists", "field": "document_id"}},
        )
    mode = active[0]
    if mode == "more_like_id":
        # The caller routes this separately to /similar after authorizing the origin.
        return translate_document_query({})
    raw = params[mode]
    if not isinstance(raw, str):
        raise ValidationError({mode: ["Search query must be a string."]})
    if len(raw) > 4096:
        raise ValidationError({mode: ["Search query exceeds 4096 characters."]})
    try:
        if mode == "query":
            ast = public_query_ast(raw)
            filters = SearchFilters()
            root = ast.root
            if root.op == "range" and root.field == "created":
                lower, upper = root.gte or root.gt, root.lte or root.lt
                first = (
                    datetime.fromisoformat(lower).replace(tzinfo=UTC) if lower else None
                )
                last = (
                    datetime.fromisoformat(upper).replace(tzinfo=UTC) if upper else None
                )
                if first and root.gt:
                    first += timedelta(days=1)
                if last:
                    last += timedelta(days=0 if root.lt else 1, milliseconds=-1)
                filters = SearchFilters(created_at_from=first, created_at_to=last)
            return SearchQuery(query="", mode="advanced", ast=ast, filters=filters)
        if not raw.strip():
            return SearchQuery(
                query="",
                mode="advanced",
                ast={
                    "version": 1,
                    "root": {
                        "op": "AND",
                        "children": [
                            {"op": "exists", "field": "document_id"},
                            {
                                "op": "NOT",
                                "child": {"op": "exists", "field": "document_id"},
                            },
                        ],
                    },
                },
            )
        return SearchQuery(query=raw, mode="simple" if mode == "text" else "title")
    except SearchQueryError as error:
        raise ValidationError({mode: [str(error)]}) from None
    except (PayloadValidationError, ValueError):
        raise ValidationError(
            {
                mode: [
                    "The search query exceeds the SEARCH contract or uses an unsupported operation.",
                ],
            },
        ) from None


def document_search_sort(request: Request) -> SearchSort:
    ordering = request.query_params.get("ordering", "")
    if not ordering:
        return SearchSort()
    field = _SORT_FIELDS.get(ordering.removeprefix("-"))
    if field is None:
        raise ValidationError(
            {
                "ordering": [
                    "SEARCH supports score, id, title, created and modified ordering.",
                ],
            },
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
    similar_document_id: int | None = None
    relational_order: bool = False


def build_document_search(
    request: Request,
    view: UnifiedSearchViewSet,
    paginator: ExternalSearchPagination,
) -> DocumentSearchPlan:
    relational_order = False
    try:
        sort = document_search_sort(request)
    except ValidationError:
        ordering = request.query_params.get("ordering", "")
        fields = [field.removeprefix("-") for field in ordering.split(",")]
        if not all(
            field in view.ordering_fields or field.startswith("custom_field_")
            for field in fields
        ):
            raise
        relational_order = True
        sort = SearchSort(field="document_id", direction="asc")
    pagination, last_page = paginator.search_pagination(request)
    backend = DjangoFilterBackend()
    filterset = backend.get_filterset(request, view.get_queryset(), view)
    filterset.queryset = PermittedObjectsFilter().filter_queryset(
        request,
        filterset.queryset,
        view,
    )
    if relational_order:
        from documents.filters import DocumentsOrderingFilter

        filterset.queryset = DocumentsOrderingFilter().filter_queryset(
            request,
            filterset.queryset,
            view,
        )
    plan = build_filtered_document_search(
        request.query_params,
        filterset,
        sort=sort,
        pagination=pagination,
        last_page=last_page,
    )
    return replace(plan, relational_order=relational_order)


def build_filtered_document_search(
    params: Mapping[str, Any],
    filterset: DocumentFilterSet,
    *,
    sort: SearchSort,
    pagination: SearchPagination,
    last_page: bool = False,
) -> DocumentSearchPlan:
    """Share public query translation and relational predicates with selection."""
    query = translate_document_query(params)
    filters = query.filters
    # These predicates are evaluated by SEARCH, never by effective_content SQL.
    data = filterset.data.copy()
    for name in DOCUMENT_TEXT_FILTERS:
        data.pop(name, None)
    filterset = type(filterset)(
        data=data,
        queryset=filterset.queryset,
        request=filterset.request,
    )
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
    if filters.created_at_from:
        documents = documents.filter(created__gte=filters.created_at_from.date())
    if filters.created_at_to:
        documents = documents.filter(created__lte=filters.created_at_to.date())
    return DocumentSearchPlan(
        query=SearchQuery(
            **{
                **query.model_dump(),
                "filters": filters,
                "sort": sort,
                "pagination": pagination,
            },
        ),
        documents=documents,
        last_page=last_page,
        similar_document_id=int(params["more_like_id"])
        if "more_like_id" in params
        else None,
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
    sent_scope = scope
    if plan.similar_document_id is not None:
        origin_scope = SearchAuthorizationScopeResolver().resolve(user)
        if plan.similar_document_id not in origin_scope.allowed_document_ids:
            raise SearchScopeViolationError("Similarity origin is not authorized.")
        from documents.search.remote.schemas import SearchAuthorizationScope

        # SEARCH excludes the origin from candidates. Add only that authorized
        # origin; all remaining relational filters still bind the candidate scope.
        sent_scope = SearchAuthorizationScope(
            user_id=scope.user_id,
            allowed_document_ids=tuple(
                sorted({*scope.allowed_document_ids, plan.similar_document_id}),
            ),
        )

    def execute(query: SearchQuery) -> SearchResponse:
        correlation = {"request_id": request_id} if request_id is not None else {}
        response = (
            client.similar_documents(
                plan.similar_document_id,
                pagination=query.pagination,
                filters=query.filters,
                scope=sent_scope,
                **correlation,
            )
            if plan.similar_document_id is not None
            else client.search_documents(query, scope=scope, **correlation)
        )
        if (
            response.pagination.page != query.pagination.page
            or response.pagination.page_size != query.pagination.page_size
        ):
            raise SearchResponseError("Search pagination does not match the request.")
        if (
            plan.similar_document_id is not None
            and plan.similar_document_id
            not in SearchAuthorizationScopeResolver().resolve(user).allowed_document_ids
        ):
            raise SearchScopeViolationError("Similarity origin authorization changed.")
        return validate_search_response(user, scope, response, documents=plan.documents)

    if plan.relational_order:
        from documents.search.remote.schemas import SearchResponse
        from documents.search.remote.schemas import SearchResultPagination

        first_query = plan.query.model_copy(
            update={"pagination": SearchPagination(page=1, page_size=100)},
        )
        first = execute(first_query)
        total = first.pagination.total
        if total > MAX_RESULT_WINDOW:
            raise ValidationError(
                {
                    "ordering": [
                        "This metadata ordering exceeds the SEARCH result window.",
                    ],
                },
            )
        hits = {hit.document_id: hit for hit in first.results}
        for number in range(2, ceil(total / 100) + 1):
            batch = execute(
                first_query.model_copy(
                    update={"pagination": SearchPagination(page=number, page_size=100)},
                ),
            )
            if batch.pagination.total != total or set(hits).intersection(
                hit.document_id for hit in batch.results
            ):
                raise SearchResponseError(
                    "Search results changed during metadata ordering.",
                )
            hits.update((hit.document_id, hit) for hit in batch.results)
        ordered = list(plan.documents.filter(pk__in=hits).values_list("pk", flat=True))
        if len(ordered) != total or len(set(ordered)) != total:
            raise SearchResponseError(
                "Search documents changed during metadata ordering.",
            )
        size = plan.query.pagination.page_size
        page = (
            max(1, ceil(total / size)) if plan.last_page else plan.query.pagination.page
        )
        if page > max(1, ceil(total / size)):
            raise NotFound("Invalid page.")
        response = SearchResponse(
            index_generation=first.index_generation,
            results=[hits[pk] for pk in ordered[(page - 1) * size : page * size]],
            pagination=SearchResultPagination(page=page, page_size=size, total=total),
        )
        validate_search_response(user, scope, response, documents=plan.documents)
        return DocumentSearchPage(
            response=response,
            scope=scope,
            all_ids=ordered if include_all_ids else None,
        )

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
