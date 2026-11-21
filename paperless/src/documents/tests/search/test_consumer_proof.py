"""Empty fake results cannot be accepted as successful migration evidence."""

from unittest import mock

import pytest

from documents.models import SearchRuntimeState
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.probes import validate_public_consumers
from documents.search.remote.schemas import SearchResponse
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory
from paperless_testing.permissions import grant_global


@pytest.mark.django_db
def test_empty_responses_for_positive_queries_do_not_create_consumer_evidence(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    user = UserFactory()
    grant_global(user, "view_document")
    DocumentFactory(owner=user, title="Known searchable title")
    with mock.patch("documents.search.remote.probes.SearchClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.search_documents.return_value = SearchResponse(
            results=[],
            pagination={"page": 1, "page_size": 20, "total": 0},
        )
        with pytest.raises(SearchResponseError, match="positive consumer probe"):
            validate_public_consumers(user, "test-generation")
        client.suggest.assert_not_called()
    assert not SearchRuntimeState.objects.filter(
        consumers_generation="test-generation",
    ).exists()
