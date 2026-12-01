"""External AI ranking cannot open the local vector or Tantivy stores."""

from unittest import mock

import pytest

from paperless_ai.indexing import retrieve_similar_nodes
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global

pytestmark = pytest.mark.django_db


def test_ai_similarity_routes_before_opening_local_store(settings, paperless_dirs):
    settings.SEARCH_MODE = "external"
    settings.SEARCH_EXTERNAL_QUERY_ENABLED = False
    user = UserFactory()
    grant_global(user, "view_document")
    document = DocumentFactory(owner=user)
    with (
        mock.patch(
            "documents.search.remote.ai.retrieve_nodes",
            return_value=[],
        ) as remote,
        mock.patch(
            "paperless_ai.indexing.read_store",
            side_effect=AssertionError("local vector retrieval"),
        ),
        mock.patch(
            "documents.search.get_backend",
            side_effect=AssertionError("local Tantivy"),
        ),
    ):
        assert retrieve_similar_nodes(document, user=user) == []
    assert remote.call_args.args[1].pk == user.pk
    assert not remote.call_args.kwargs["documents"].filter(pk=document.pk).exists()


@pytest.mark.parametrize("strategy,relation", [("lexical", "eq"), ("hybrid", "gte")])
def test_remote_ai_revalidates_full_scope_after_hydration(
    settings, paperless_dirs, strategy, relation,
):
    from documents.search.remote.ai import retrieve_nodes
    from documents.search.remote.schemas import SearchResponse

    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_AI_STRATEGY = strategy
    user = UserFactory()
    grant_global(user, "view_document")
    document = DocumentFactory(owner=user, content="authorized context")
    with (
        mock.patch("documents.search.remote.ai.ensure_external_ready"),
        mock.patch("documents.search.remote.ai.SearchClient") as client,
    ):
        client.return_value.__enter__.return_value.search_documents.return_value = (
            SearchResponse(
                results=[{"document_id": document.pk}],
                pagination={
                    "page": 1,
                    "page_size": 5,
                    "total": 1,
                    "total_relation": relation,
                },
            )
        )
        nodes = retrieve_nodes("question", user)
    assert len(nodes) == 1
    assert nodes[0].metadata["document_id"] == document.pk
