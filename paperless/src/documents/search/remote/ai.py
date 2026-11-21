"""SEARCH retrieval for AI, with the same current Django/guardian boundary."""

from django.conf import settings
from django.contrib.auth.models import User

from documents.models import Document
from documents.search.cutover import ensure_external_ready
from documents.search.remote.authorization import SearchAuthorizationScopeResolver
from documents.search.remote.authorization import validate_search_response
from documents.search.remote.client import SearchClient
from documents.search.remote.config import query_generation
from documents.search.remote.exceptions import SearchScopeViolationError
from documents.search.remote.schemas import SearchPagination
from documents.search.remote.schemas import SearchQuery
from documents.versioning import annotate_effective_content


def retrieval_actor(user, document=None):
    if user is not None:
        return user
    if settings.SEARCH_INTERNAL_USER_ID:
        return User.objects.get(pk=settings.SEARCH_INTERNAL_USER_ID)
    return document.owner if document is not None and document.owner_id else None


def retrieve_nodes(text, user, *, documents=None, limit=5, source_document_id=None):
    generation = ensure_external_ready()
    from llama_index.core.schema import NodeWithScore
    from llama_index.core.schema import TextNode

    documents = documents if documents is not None else Document.objects.all()
    scope = SearchAuthorizationScopeResolver().resolve(user, documents=documents)
    sent_scope = scope
    if source_document_id is not None:
        from documents.search.remote.schemas import SearchAuthorizationScope

        if (
            source_document_id
            not in SearchAuthorizationScopeResolver().resolve(user).allowed_document_ids
        ):
            raise SearchScopeViolationError("AI similarity origin is not authorized.")
        sent_scope = SearchAuthorizationScope(
            user_id=scope.user_id,
            allowed_document_ids=tuple(
                sorted({*scope.allowed_document_ids, source_document_id}),
            ),
        )
    generation_token = query_generation.set(generation)
    try:
        with SearchClient() as client:
            response = (
                client.similar_documents(
                    source_document_id,
                    scope=sent_scope,
                    pagination=SearchPagination(page_size=min(limit, 100)),
                )
                if source_document_id is not None
                else client.search_documents(
                    SearchQuery(
                        query=text[:4096],
                        strategy=settings.SEARCH_AI_STRATEGY,
                        pagination=SearchPagination(page_size=min(limit, 100)),
                    ),
                    scope=scope,
                )
            )
    finally:
        query_generation.reset(generation_token)
    validation = {
        "documents": documents,
        "allow_lower_bound": source_document_id is None
        and settings.SEARCH_AI_STRATEGY == "hybrid",
    }
    validate_search_response(user, scope, response, **validation)
    if (
        source_document_id is not None
        and source_document_id
        not in SearchAuthorizationScopeResolver().resolve(user).allowed_document_ids
    ):
        raise SearchScopeViolationError("AI similarity origin authorization changed.")
    ids = [hit.document_id for hit in response.results]
    loaded = annotate_effective_content(documents.filter(pk__in=ids)).in_bulk()
    if set(loaded) != set(ids):
        raise SearchScopeViolationError(
            "AI search documents disappeared during hydration.",
        )
    validate_search_response(user, scope, response, **validation)
    return [
        NodeWithScore(
            node=TextNode(
                text=loaded[hit.document_id].get_effective_content() or "",
                metadata={
                    "document_id": hit.document_id,
                    "title": loaded[hit.document_id].title,
                },
            ),
            score=hit.score or 0.0,
        )
        for hit in response.results
    ]
