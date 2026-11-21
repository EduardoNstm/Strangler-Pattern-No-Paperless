"""Durable delivery gates, independent of a message's retry header."""

from datetime import timedelta
from unittest import mock

import pytest
from celery.exceptions import Retry
from django.utils import timezone

from documents import bulk_edit
from documents.models import SearchSyncState
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchRateLimitError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.reconciliation import run_search_sync
from documents.tasks import recover_search_index
from documents.tasks import sync_document_to_search
from paperless_testing.factories import DocumentFactory
from paperless_testing.search_contract import completed_receipt

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def delivery_settings(settings, paperless_dirs):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with mock.patch.object(sync_document_to_search, "apply_async") as publish:
        yield publish


def broker_delivery(document_id, **kwargs):
    sync_document_to_search.push_request(
        called_directly=False,
        is_eager=False,
        retries=0,
    )
    try:
        sync_document_to_search.run(document_id, **kwargs)
    finally:
        sync_document_to_search.pop_request()


def test_retry_after_and_budget_survive_fresh_message_headers():
    document = DocumentFactory()
    with (
        mock.patch("documents.search.remote.tasks.SearchClient") as client,
        mock.patch.object(sync_document_to_search, "retry", side_effect=Retry) as retry,
    ):
        upsert = client.return_value.__enter__.return_value.upsert_document
        upsert.side_effect = SearchRateLimitError(retry_after=600)
        for number in range(6):
            SearchSyncState.objects.filter(pk=document.pk).update(
                next_retry_at=timezone.now() - timedelta(seconds=1),
            )
            with pytest.raises(Retry if number < 5 else SearchRateLimitError):
                broker_delivery(document.pk)
            state = SearchSyncState.objects.get(pk=document.pk)
            assert state.attempt_count == state.retry_count == number + 1
            if number < 5:
                assert state.next_retry_at >= state.last_attempt_at + timedelta(
                    seconds=600,
                )
            else:
                assert state.next_retry_at is None
        assert retry.call_count == 5
        assert all(call.kwargs["countdown"] == 600 for call in retry.call_args_list)
        broker_delivery(document.pk)
        assert upsert.call_count == 6
        assert state.blocked_reason == "Quarantined"


def test_quarantine_cannot_be_released_by_a_cooldown():
    document = DocumentFactory()
    SearchSyncState.objects.filter(pk=document.pk).update(
        attempt_count=6,
        retry_count=6,
        blocked_reason="RetryExhausted",
        next_retry_at=timezone.now() - timedelta(seconds=1),
    )
    with (
        mock.patch("documents.search.remote.tasks.SearchClient") as client,
        mock.patch.object(sync_document_to_search, "retry", side_effect=Retry),
    ):
        client.return_value.__enter__.return_value.upsert_document.side_effect = (
            SearchUnavailableError()
        )
        broker_delivery(document.pk)
        client.return_value.__enter__.return_value.upsert_document.assert_not_called()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.attempt_count == 6
    assert state.retry_count == 6
    assert state.blocked_reason == "RetryExhausted"


def test_worker_lost_on_final_attempt_becomes_terminal():
    document = DocumentFactory()
    SearchSyncState.objects.filter(pk=document.pk).update(
        retry_count=6, delivery_lease_until=timezone.now() - timedelta(seconds=1),
    )
    with mock.patch("documents.search.remote.tasks.SearchClient") as client:
        broker_delivery(document.pk)
        client.assert_not_called()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.blocked_reason == "Quarantined"
    assert recover_search_index() == 0


def test_permanent_gate_requires_admin_and_keeps_attempt_history(delivery_settings):
    document = DocumentFactory()
    with mock.patch("documents.search.remote.tasks.SearchClient") as client:
        upsert = client.return_value.__enter__.return_value.upsert_document
        upsert.side_effect = SearchAuthenticationError()
        broker_delivery(document.pk)
        broker_delivery(document.pk, replay=True)
        assert upsert.call_count == 1
        assert recover_search_index() == 0
        assert run_search_sync("reconcile")["blocked"] == 1
        assert run_search_sync("reconcile", retry_permanent=True)["enqueued"] == 1
        state = SearchSyncState.objects.get(pk=document.pk)
        assert state.attempt_count == 1
        upsert.side_effect = lambda doc_id, payload: {
            **completed_receipt(doc_id, payload),
            "status_code": 200,
            "request_id": None,
        }
        broker_delivery(document.pk)
    state.refresh_from_db()
    assert state.attempt_count == 2
    assert state.source_version == state.last_synced_version == 1
    assert state.blocked_reason == ""


def test_recovery_skips_live_claims_and_future_retries(delivery_settings):
    first, second, third = DocumentFactory.create_batch(3)
    SearchSyncState.objects.filter(pk=first.pk).update(
        delivery_lease_until=timezone.now() + timedelta(minutes=1),
    )
    SearchSyncState.objects.filter(pk=second.pk).update(
        next_retry_at=timezone.now() + timedelta(minutes=1),
    )
    SearchSyncState.objects.filter(pk=third.pk).update(
        delivery_lease_until=timezone.now() - timedelta(seconds=1),
    )
    assert recover_search_index() == 1
    delivery_settings.assert_called_once_with(args=(third.pk,), retry=False)


def test_new_revision_invalidates_old_claim_and_retry():
    document = DocumentFactory(title="before")
    SearchSyncState.objects.filter(pk=document.pk).update(
        attempt_count=4,
        retry_count=4,
        blocked_reason="SearchContractError",
        next_retry_at=timezone.now() + timedelta(minutes=10),
        delivery_lease_until=timezone.now() + timedelta(minutes=10),
    )
    document.title = "corrected"
    document.save(update_fields=["title"])
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 2
    assert state.attempt_count == state.retry_count == 0
    assert state.blocked_reason == ""
    assert (
        state.delivery_lease_until
        is state.delivery_token
        is state.next_retry_at
        is None
    )


def test_merge_retires_old_logical_ids_and_reconciliation_replays_them():
    root = DocumentFactory(content="original")
    source = DocumentFactory(content="merged OCR")
    with mock.patch("documents.bulk_edit.bulk_update_documents.apply_async"):
        bulk_edit.merge_as_versions([root.pk, source.pk], root_document_id=root.pk)
    retired = SearchSyncState.objects.get(pk=source.pk)
    assert retired.desired_operation == "DELETE"
    assert retired.source_version == 2
    summary = run_search_sync("reconcile")
    assert summary["deletes_enqueued"] == 1
    assert summary["blocked"] == 0


def test_admin_retries_a_failed_replay_of_an_acknowledged_revision():
    document = DocumentFactory()
    SearchSyncState.objects.filter(pk=document.pk).update(
        last_synced_version=1,
        last_error="SearchAuthenticationError",
        blocked_reason="SearchAuthenticationError",
    )
    assert run_search_sync("reconcile", retry_permanent=True)["enqueued"] == 1
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 1
    assert state.blocked_reason == ""
