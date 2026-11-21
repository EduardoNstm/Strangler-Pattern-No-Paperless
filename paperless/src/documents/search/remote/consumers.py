"""Authorized adapters shared by global search, autocomplete and AI consumers."""

from documents.models import Document
from documents.search.remote.authorization import SearchAuthorizationScopeResolver
from documents.search.remote.authorization import validate_search_response
from documents.search.remote.client import SearchClient
from documents.search.remote.documents import translate_document_query
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.schemas import SearchPagination


def autocomplete(user, term, limit, *, config=None):
    from rest_framework.exceptions import ValidationError

    if len(term) > 100 or not 1 <= limit <= 20:
        raise ValidationError(
            {
                "term": [
                    "SEARCH supports terms up to 100 characters and limits from 1 to 20.",
                ],
            },
        )
    scope = SearchAuthorizationScopeResolver().resolve(user)
    if len(term) < 2:
        return []
    with SearchClient(config) if config else SearchClient() as client:
        result = client.suggest(term, limit=min(limit, 20), scope=scope)
    current = SearchAuthorizationScopeResolver().resolve(user)
    if set(scope.allowed_document_ids) != set(current.allowed_document_ids):
        raise SearchScopeViolationError("Suggestion authorization changed.")
    if len(result.suggestions) > min(limit, 20):
        raise SearchScopeViolationError(
            "Suggestion response exceeds the requested limit.",
        )
    return result.suggestions


def global_documents(user, text, limit=3, *, config=None):
    query = translate_document_query({"text": text})
    query = query.model_copy(update={"pagination": SearchPagination(page_size=limit)})
    scope = SearchAuthorizationScopeResolver().resolve(user)
    with SearchClient(config) if config else SearchClient() as client:
        result = client.search_documents(query, scope=scope)
    validate_search_response(user, scope, result)
    ids = [hit.document_id for hit in result.results]
    documents = Document.objects.filter(pk__in=ids).in_bulk()
    if set(ids) != set(documents):
        raise SearchScopeViolationError(
            "Search documents disappeared during hydration.",
        )
    validate_search_response(user, scope, result)
    return [documents[pk] for pk in ids]


def similar_ids(user, document_id, limit):
    scope = SearchAuthorizationScopeResolver().resolve(user)
    if document_id not in scope.allowed_document_ids:
        raise SearchScopeViolationError("Similarity origin is not authorized.")
    with SearchClient() as client:
        result = client.similar_documents(
            document_id,
            scope=scope,
            pagination=SearchPagination(page_size=min(limit, 100)),
        )
    validate_search_response(user, scope, result)
    return [hit.document_id for hit in result.results]
