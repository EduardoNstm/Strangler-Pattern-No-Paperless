"""Current Django permissions for logical documents sent to external SEARCH."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from django.contrib.auth.models import User
from pydantic import ValidationError

from documents.models import Document
from documents.permissions import ViewDocumentsPermissions
from documents.permissions import permitted_document_ids
from documents.search.remote.exceptions import SearchScopeContractError
from documents.search.remote.exceptions import SearchScopeResolutionError
from documents.search.remote.exceptions import SearchScopeTooLargeError
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.exceptions import SearchUserNotAuthenticatedError
from documents.search.remote.exceptions import SearchUserPermissionError
from documents.search.remote.schemas import MAX_SEARCH_SCOPE_IDS
from documents.search.remote.schemas import SearchAuthorizationScope
from documents.search.remote.schemas import SearchResponse

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser
    from django.db.models import QuerySet

    from documents.search.remote.client import SearchClient
    from documents.search.remote.schemas import SearchQuery

logger = logging.getLogger("paperless.search.remote")


class SearchAuthorizationScopeResolver:
    def resolve(
        self,
        user: User | AnonymousUser | None,
        *,
        documents: QuerySet[Document] | None = None,
    ) -> SearchAuthorizationScope:
        if user is None or not user.is_authenticated or user.pk is None:
            raise SearchUserNotAuthenticatedError(
                "Search requires an authenticated user.",
            )
        try:
            # A fresh instance avoids Django's per-instance permission cache and
            # observes deactivation, superuser changes and group membership changes.
            current_user = User.objects.get(pk=user.pk)
            if not current_user.is_active or not current_user.has_perms(
                ViewDocumentsPermissions.perms_map["POST"],
            ):
                raise SearchUserPermissionError(
                    "Document viewing permission is required.",
                )
            eligible = Document.objects.filter(
                root_document_id__isnull=True,
                deleted_at__isnull=True,
                pk__in=permitted_document_ids(current_user),
            )
            if documents is not None:
                eligible = eligible.filter(pk__in=documents.order_by().values("pk"))
            ids = tuple(
                eligible.order_by("pk").values_list("pk", flat=True)[
                    : MAX_SEARCH_SCOPE_IDS + 1
                ],
            )
            # The extra row detects overflow. Never send a partial scope.
            if len(ids) > MAX_SEARCH_SCOPE_IDS:
                raise SearchScopeTooLargeError(
                    "Search authorization scope exceeds the supported ID limit.",
                )
            return SearchAuthorizationScope(
                user_id=current_user.pk,
                allowed_document_ids=ids,
            )
        except User.DoesNotExist:
            raise SearchUserNotAuthenticatedError(
                "Search user is unavailable.",
            ) from None
        except SearchServiceError as error:
            logger.warning("Search authorization category=%s", type(error).__name__)
            raise
        except ValidationError:
            raise SearchScopeContractError(
                "Incompatible search authorization scope.",
            ) from None
        except Exception:
            logger.warning("Search authorization category=SearchScopeResolutionError")
            raise SearchScopeResolutionError(
                "Unable to resolve search authorization.",
            ) from None


def validate_search_response(
    user: User | AnonymousUser | None,
    scope: SearchAuthorizationScope,
    response: SearchResponse,
    *,
    documents: QuerySet[Document] | None = None,
    allow_lower_bound: bool = False,
) -> SearchResponse:
    """Reject the entire response when access changed, including off-page IDs.

    Recompute using ID-only queries in bulk. Discarding individual hits would
    leave snippets and totals based on an invalid authorization snapshot.
    """
    if not isinstance(scope, SearchAuthorizationScope):
        raise SearchScopeContractError(
            "An explicit search authorization scope is required.",
        )
    try:
        scope = SearchAuthorizationScope.model_validate(scope)
    except ValidationError:
        raise SearchScopeContractError("Invalid search authorization scope.") from None
    try:
        # Revalidate even model_construct/model_copy instances before examining IDs.
        response = SearchResponse.model_validate(response)
    except ValidationError:
        raise SearchScopeViolationError(
            "Invalid search response.",
        ) from None
    if user is None or scope.user_id != user.pk:
        raise SearchScopeViolationError("Search authorization subject does not match.")
    current = SearchAuthorizationScopeResolver().resolve(user, documents=documents)
    authorized = set(scope.allowed_document_ids)
    result_ids = [hit.document_id for hit in response.results]
    pagination = response.pagination
    remaining = max(0, pagination.total - (pagination.page - 1) * pagination.page_size)
    if (
        (response.pagination.total_relation != "eq" and not allow_lower_bound)
        or authorized != set(current.allowed_document_ids)
        or not set(result_ids).issubset(authorized)
        or len(result_ids) != len(set(result_ids))
        or response.pagination.total > len(authorized)
        or len(result_ids) != min(pagination.page_size, remaining)
    ):
        logger.warning("Search authorization category=SearchScopeViolationError")
        raise SearchScopeViolationError(
            "Search response violates current document authorization.",
        )
    return response


def search_documents_for_user(
    user: User | AnonymousUser | None,
    query: SearchQuery,
    *,
    client: SearchClient,
    request_id: str | None = None,
) -> SearchResponse:
    """Integration entry point for PAPERLESS-06, independent of public views."""
    scope = SearchAuthorizationScopeResolver().resolve(user)
    response = client.search_documents(query, scope=scope, request_id=request_id)
    return validate_search_response(
        user,
        scope,
        response,
        allow_lower_bound=query.strategy == "hybrid",
    )
