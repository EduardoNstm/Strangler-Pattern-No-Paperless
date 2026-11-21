"""Read-only positive and negative probes using the user's actual IAM scope."""

import re

from django.utils import timezone

from documents.models import Document
from documents.models import SearchRuntimeState
from documents.search.remote.authorization import SearchAuthorizationScopeResolver
from documents.search.remote.authorization import validate_search_response
from documents.search.remote.client import SearchClient
from documents.search.remote.config import query_generation
from documents.search.remote.consumers import autocomplete
from documents.search.remote.consumers import global_documents
from documents.search.remote.consumers import similar_ids
from documents.search.remote.documents import translate_document_query
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.schemas import SearchQuery


def validate_public_consumers(user, generation):
    token = query_generation.set(generation)
    try:
        _validate_public_consumers(user, generation)
    finally:
        query_generation.reset(token)


def _validate_public_consumers(user, generation):
    scope = SearchAuthorizationScopeResolver().resolve(user)
    candidates = Document.objects.filter(pk__in=scope.allowed_document_ids).order_by(
        "pk",
    )
    sample = next(
        (
            document
            for document in candidates[:100]
            if re.search(r"[^\W_]{2,}", document.title)
        ),
        None,
    )
    if sample is None:
        raise SearchResponseError(
            "A visible document is required for consumer validation.",
        )
    token = re.search(r"[^\W_]{2,}", sample.title)[0][:64]
    sample_documents = Document.objects.filter(pk=sample.pk)
    sample_scope = SearchAuthorizationScopeResolver().resolve(
        user, documents=sample_documents,
    )
    with SearchClient() as client:
        for params in (
            {"text": token},
            {"title_search": token},
            {"title_content": token},
            {"search": token},
            {"query": "created:" + sample.created.isoformat()},
            {},
        ):
            response = client.search_documents(
                translate_document_query(params),
                scope=sample_scope,
            )
            validate_search_response(
                user, sample_scope, response, documents=sample_documents,
            )
            if response.pagination.total != 1 or [
                hit.document_id for hit in response.results
            ] != [sample.pk]:
                raise SearchResponseError(
                    "A positive consumer probe did not return its document.",
                )
        negative = client.search_documents(
            SearchQuery(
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
            ),
            scope=sample_scope,
        )
        validate_search_response(
            user, sample_scope, negative, documents=sample_documents,
        )
        if negative.results or negative.pagination.total:
            raise SearchResponseError("A negative consumer probe returned documents.")
        suggestions = client.suggest(token[:2], limit=3, scope=sample_scope)
        if not suggestions.suggestions:
            raise SearchResponseError(
                "Autocomplete returned no suggestion for a known title.",
            )
    autocomplete(user, token[:2], 3)
    if not global_documents(user, token, 3):
        raise SearchResponseError("Global search returned no known title.")
    similar_ids(user, sample.pk, 3)
    from documents.search.routing import search_mode

    # Validation can persist evidence, but must preserve the serving mode.
    runtime, _ = SearchRuntimeState.objects.get_or_create(
        pk=1,
        defaults={"mode": search_mode()},
    )
    runtime.consumers_verified_at = timezone.now()
    runtime.consumers_generation = generation
    runtime.save(update_fields=["consumers_verified_at", "consumers_generation"])
