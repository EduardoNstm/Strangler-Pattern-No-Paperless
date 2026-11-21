"""Administrative recovery through real ORM, Celery task and mocked ACL HTTP."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from unittest import mock

import httpx
import pytest
from django.core.management import CommandError
from django.core.management import call_command
from django.db import connection
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from kombu.exceptions import OperationalError

from documents.models import Document
from documents.models import SearchSyncLease
from documents.models import SearchSyncRun
from documents.models import SearchSyncState
from documents.search.remote import reconciliation
from documents.search.remote.reconciliation import LEASE_NAME
from documents.search.remote.reconciliation import SyncBusyError
from documents.search.remote.reconciliation import SyncRunError
from documents.search.remote.reconciliation import discovery_lease
from documents.search.remote.reconciliation import run_search_sync
from documents.tasks import reconcile_search_index
from documents.tasks import sync_document_to_search
from paperless.network import PinnedHostHTTPTransport
from paperless.settings.custom import parse_beat_schedule
from paperless_testing.factories import DocumentFactory
from paperless_testing.search_contract import completed_http_response

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def configuration(settings, paperless_dirs, monkeypatch, httpx_mock):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    settings.SEARCH_SERVICE_URL = "https://search.internal/"
    settings.SEARCH_SERVICE_TOKEN = "test-service-token"
    settings.SEARCH_SYNC_BATCH_SIZE = 100
    settings.SEARCH_SYNC_MAX_BATCH_SIZE = 1000
    settings.CHANNEL_LAYERS = {
        "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
    }
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )


@pytest.fixture(autouse=True)
def publisher():
    with mock.patch.object(sync_document_to_search, "apply_async") as publish:
        yield publish


@pytest.fixture
def remote(httpx_mock):
    records = {}

    def receive(request):
        assert not connection.in_atomic_block
        document_id = int(request.url.path.rsplit("/", 1)[1])
        payload = json.loads(request.content) if request.method == "PUT" else None
        version = (
            payload["source_version"]
            if payload
            else int(request.url.params["source_version"])
        )
        previous = records.get(document_id)
        if previous and previous["version"] > version:
            return httpx.Response(409)
        records[document_id] = {
            "version": version,
            "operation": request.method,
            "payload": payload,
        }
        return completed_http_response(request)

    httpx_mock.add_callback(receive, is_reusable=True)
    return records


def deliver(publisher):
    calls = publisher.call_args_list[:]
    publisher.reset_mock()
    for call in calls:
        result = sync_document_to_search.apply(
            args=call.kwargs["args"],
            kwargs=call.kwargs.get("kwargs", {}),
        )
        assert result.successful(), result.result


@pytest.mark.parametrize("operation", ["backfill", "reconcile"])
def test_empty_database(operation, settings, publisher):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    summary = run_search_sync(operation)
    assert summary["examined"] == summary["enqueued"] == summary["cursor"] == 0
    assert summary["status"] == "completed"
    assert SearchSyncRun.objects.get(pk=summary["run_id"]).finished_at
    publisher.assert_not_called()


@pytest.mark.parametrize(
    "count,batch_size",
    [(1, 1), (5, 1), (5, 2), (5, 100), (5, 1000)],
)
def test_initial_migration_batches_and_real_delivery(
    count,
    batch_size,
    settings,
    publisher,
    remote,
):
    documents = DocumentFactory.create_batch(count)
    assert not SearchSyncState.objects.exists()
    before = list(Document.objects.values("pk", "title", "content", "modified"))
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    progress = []
    summary = run_search_sync(
        "backfill",
        batch_size=batch_size,
        progress=progress.append,
    )
    assert summary["examined"] == summary["enqueued"] == count
    assert summary["cursor"] == max(document.pk for document in documents)
    assert summary["remote_completion"] == "not awaited"
    assert len(progress) == (count + batch_size - 1) // batch_size
    assert set(
        SearchSyncState.objects.values_list("last_synced_version", flat=True),
    ) == {0}
    deliver(publisher)
    assert len(remote) == count
    assert set(
        SearchSyncState.objects.values_list("last_synced_version", flat=True),
    ) == {1}
    assert list(Document.objects.values("pk", "title", "content", "modified")) == before


def test_only_active_roots_use_existing_effective_content_mapper(
    settings,
    publisher,
    remote,
):
    root = DocumentFactory(content="original")
    DocumentFactory(root_document=root, version_index=1, content="old")
    DocumentFactory(root_document=root, version_index=2, content="effective")
    deleted = DocumentFactory()
    deleted.delete()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    summary = run_search_sync("backfill", batch_size=1)
    assert summary["examined"] == summary["enqueued"] == 1
    deliver(publisher)
    assert set(remote) == {root.pk}
    assert remote[root.pk]["payload"]["content"] == "effective"


@pytest.mark.parametrize("size", [0, -1, 1001, True])
def test_invalid_batch_size_has_no_side_effect(size, settings, publisher):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with pytest.raises(SyncRunError, match="between 1 and 1000"):
        run_search_sync("backfill", batch_size=size)
    assert not SearchSyncRun.objects.exists()
    assert not SearchSyncLease.objects.exists()
    publisher.assert_not_called()


def test_batch_defaults_and_maximum_are_configurable(settings):
    settings.SEARCH_SYNC_BATCH_SIZE = 2
    settings.SEARCH_SYNC_MAX_BATCH_SIZE = 3
    assert reconciliation.validate_batch_size(None) == 2
    assert reconciliation.validate_batch_size(3) == 3
    with pytest.raises(SyncRunError):
        reconciliation.validate_batch_size(4)


def test_broker_failure_keeps_cursor_and_intent_then_resumes(
    settings,
    publisher,
    remote,
):
    documents = DocumentFactory.create_batch(4)
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    publisher.side_effect = [None, OperationalError("secret broker address")]
    summary = run_search_sync("backfill", batch_size=4)
    assert summary["status"] == "failed"
    assert summary["cursor"] == documents[0].pk
    assert summary["examined"] == summary["enqueued"] == 1
    assert summary["scheduling_failures"] == 1
    assert (
        SearchSyncState.objects.get(pk=documents[1].pk).last_error == "OperationalError"
    )
    assert not SearchSyncState.objects.filter(pk=documents[2].pk).exists()
    assert "secret" not in json.dumps(summary)
    publisher.side_effect = None
    publisher.reset_mock()
    resumed = run_search_sync(
        "backfill",
        resume=uuid.UUID(summary["run_id"]),
        batch_size=2,
    )
    assert resumed["status"] == "completed"
    assert resumed["enqueued"] == resumed["examined"] == 4
    assert resumed["scheduling_failures"] == 1
    assert [call.kwargs["args"][0] for call in publisher.call_args_list] == [
        d.pk for d in documents[1:]
    ]
    assert set(SearchSyncState.objects.values_list("source_version", flat=True)) == {1}
    deliver(publisher)
    sync_document_to_search(documents[0].pk)
    assert len(remote) == 4


def test_interrupt_after_publish_replays_without_new_revision(
    settings,
    publisher,
    remote,
):
    documents = DocumentFactory.create_batch(3)
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    publisher.side_effect = [None, KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        run_search_sync("backfill", batch_size=3)
    run = SearchSyncRun.objects.get()
    assert run.cursor == documents[0].pk
    assert run.status == "interrupted"
    assert SearchSyncState.objects.get(pk=documents[1].pk).source_version == 1
    publisher.side_effect = None
    publisher.reset_mock()
    run_search_sync("backfill", resume=run.pk)
    assert publisher.call_count == 2
    assert set(SearchSyncState.objects.values_list("source_version", flat=True)) == {1}
    deliver(publisher)
    sync_document_to_search(documents[0].pk)
    assert len(remote) == 3


def test_resume_preserves_fixed_range(settings, publisher):
    documents = DocumentFactory.create_batch(3)
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    summary = run_search_sync("backfill", batch_size=1, max_batches=1)
    assert summary["status"] == "running"
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    later = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    run_search_sync("backfill", resume=uuid.UUID(summary["run_id"]))
    run = SearchSyncRun.objects.get()
    assert run.upper_bound == run.cursor == documents[-1].pk
    assert not SearchSyncState.objects.filter(pk=later.pk).exists()
    assert publisher.call_count == 3


@pytest.mark.parametrize("operation", ["backfill", "reconcile"])
def test_dry_run_only_reads_and_counts_candidates(operation, settings, publisher):
    DocumentFactory()
    root = DocumentFactory()
    DocumentFactory(root_document=root, version_index=1)
    deleted = DocumentFactory()
    deleted.delete()
    SearchSyncState.objects.create(
        document_id=9999,
        desired_operation="DELETE",
        payload_hash="",
    )
    before = list(SearchSyncState.objects.values())
    with CaptureQueriesContext(connection) as queries:
        summary = run_search_sync(operation, dry_run=True, batch_size=1)
    assert not [
        q
        for q in queries
        if q["sql"].lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}
    ]
    assert summary["run_id"] is None
    assert summary["status"] == "dry-run"
    assert summary["enqueued"] == 0
    assert summary["candidates"] == (2 if operation == "backfill" else 4)
    assert summary["delete_candidates"] == (0 if operation == "backfill" else 2)
    assert list(SearchSyncState.objects.values()) == before
    assert not SearchSyncRun.objects.exists()
    assert not SearchSyncLease.objects.exists()
    publisher.assert_not_called()


def test_dry_resume_does_not_change_checkpoint(settings, publisher):
    DocumentFactory.create_batch(3)
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    summary = run_search_sync("backfill", batch_size=1, max_batches=1)
    before = list(SearchSyncRun.objects.values())
    publisher.reset_mock()
    preview = run_search_sync(
        "backfill",
        resume=uuid.UUID(summary["run_id"]),
        dry_run=True,
    )
    assert preview["candidates"] == 2
    assert list(SearchSyncRun.objects.values()) == before
    assert SearchSyncState.objects.count() == 1
    publisher.assert_not_called()


def test_synced_state_is_skipped_but_full_backfill_replays_same_revision(
    settings,
    publisher,
    remote,
):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    run_search_sync("backfill")
    deliver(publisher)
    assert run_search_sync("reconcile")["enqueued"] == 0
    publisher.assert_not_called()
    remote.clear()  # Simulate a lost remote index that cannot be inspected.
    summary = run_search_sync("backfill")
    assert summary["enqueued"] == 1
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1
    deliver(publisher)
    assert remote[document.pk]["version"] == 1
    assert "not verified" in summary["remote_inspection"]


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_exhausted_worker_retries_are_recovered_by_reconcile(
    failure,
    settings,
    publisher,
    httpx_mock,
):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    run_search_sync("backfill")
    httpx_mock.add_exception(failure("search down"), is_reusable=True)
    assert sync_document_to_search.apply(args=(document.pk,)).failed()
    assert len(httpx_mock.get_requests()) == 6
    pending = SearchSyncState.objects.get(pk=document.pk)
    assert pending.last_synced_version == 0
    publisher.reset_mock()
    httpx_mock.add_callback(completed_http_response)
    assert run_search_sync("reconcile", retry_permanent=True)["enqueued"] == 1
    deliver(publisher)
    pending.refresh_from_db()
    assert pending.last_synced_version == pending.source_version == 1
    assert pending.last_error == ""


def test_deleted_roots_and_hard_deleted_tombstones_are_reconciled(
    settings,
    publisher,
    remote,
):
    deleted = DocumentFactory()
    deleted.delete()  # Deleted while integration was disabled: no state yet.
    SearchSyncState.objects.create(
        document_id=5000,
        desired_operation="DELETE",
        payload_hash="",
        source_version=7,
    )
    SearchSyncState.objects.create(
        document_id=5001,
        desired_operation="UPSERT",
        payload_hash="old",
        source_version=3,
    )
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    summary = run_search_sync("reconcile", batch_size=1)
    assert summary["examined"] == summary["deletes_enqueued"] == 3
    assert summary["inconsistencies"] == 1
    deliver(publisher)
    assert {pk: value["version"] for pk, value in remote.items()} == {
        deleted.pk: 1,
        5000: 7,
        5001: 4,
    }
    assert all(value["operation"] == "DELETE" for value in remote.values())
    assert run_search_sync("reconcile")["enqueued"] == 0
    assert run_search_sync("reconcile", replay_deletes=True)["deletes_enqueued"] == 3
    deliver(publisher)


def test_pending_deletion_after_outage_is_recovered(settings, publisher, httpx_mock):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    document = DocumentFactory()
    document.delete()
    publisher.reset_mock()
    httpx_mock.add_response(status_code=503, is_reusable=True)
    assert sync_document_to_search.apply(args=(document.pk,)).failed()
    httpx_mock.add_response(status_code=204)
    assert run_search_sync("reconcile", retry_permanent=True)["deletes_enqueued"] == 1
    deliver(publisher)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 2
    assert httpx_mock.get_requests()[-1].method == "DELETE"


@pytest.mark.parametrize(
    "category",
    [
        "SearchAuthenticationError",
        "SearchAuthorizationError",
        "SearchContractError",
        "SearchConfigurationError",
        "SearchVersionConflictError",
        "SearchResponseError",
    ],
)
def test_permanent_errors_require_explicit_retry(category, settings, publisher):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    document = DocumentFactory()
    SearchSyncState.objects.filter(pk=document.pk).update(last_error=category)
    publisher.reset_mock()
    assert run_search_sync("reconcile")["blocked"] == 1
    assert run_search_sync("backfill")["blocked"] == 1
    publisher.assert_not_called()
    assert run_search_sync("reconcile", retry_permanent=True)["enqueued"] == 1
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1


@pytest.mark.parametrize("mutation", ["update", "delete", "restore"])
def test_mutations_between_prepare_and_delivery_use_newest_revision(
    mutation,
    settings,
    publisher,
    remote,
):
    document = DocumentFactory(title="old")
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    if mutation == "restore":
        document.delete()
        publisher.reset_mock()
    summary = run_search_sync("reconcile" if mutation == "restore" else "backfill")
    if mutation == "update":
        document.title = "latest"
        document.save(update_fields=["title"])
    elif mutation == "delete":
        document.delete()
    else:
        document.restore(strict=False)
    deliver(publisher)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 2
    assert remote[document.pk]["version"] == 2
    assert remote[document.pk]["operation"] == (
        "DELETE" if mutation == "delete" else "PUT"
    )
    assert summary["enqueued"] == 1
    if mutation == "update":
        assert remote[document.pk]["payload"]["title"] == "latest"


def test_old_http_completion_during_backfill_cannot_ack_new_revision(
    settings,
    publisher,
    httpx_mock,
):
    document = DocumentFactory(title="old")
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    run_search_sync("backfill")

    def receive(request):
        document.title = "new"
        document.save(update_fields=["title"])
        return completed_http_response(request)

    httpx_mock.add_callback(receive)
    deliver(publisher)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 2
    assert state.last_synced_version == 0
    assert run_search_sync("reconcile")["enqueued"] == 1


def test_delete_during_discovery_does_not_resurrect_root(settings, publisher):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    prepare = reconciliation.prepare_item

    def remove(document_id, run, *, owner):
        document.delete()
        return prepare(document_id, run, owner=owner)

    with mock.patch.object(reconciliation, "prepare_item", side_effect=remove):
        summary = run_search_sync("backfill")
    assert summary["skipped"] == 1
    assert SearchSyncState.objects.get(pk=document.pk).desired_operation == "DELETE"


def test_unobserved_database_update_and_inconsistent_ack_are_repaired(
    settings,
    publisher,
    remote,
):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    document = DocumentFactory(title="old")
    deliver(publisher)
    Document.objects.filter(pk=document.pk).update(title="database truth")
    SearchSyncState.objects.filter(pk=document.pk).update(last_synced_version=10)
    summary = run_search_sync("reconcile")
    assert summary["inconsistencies"] == summary["enqueued"] == 1
    deliver(publisher)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version > 10
    assert remote[document.pk]["payload"]["title"] == "database truth"


def test_internal_version_with_inconsistent_state_is_blocked(settings, publisher):
    root = DocumentFactory()
    version = DocumentFactory(root_document=root, version_index=1)
    SearchSyncState.objects.create(document_id=version.pk, payload_hash="bad")
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    summary = run_search_sync("reconcile")
    assert summary["blocked"] == summary["inconsistencies"] == 1
    assert [call.kwargs["args"][0] for call in publisher.call_args_list] == [root.pk]


def test_replay_success_clears_prior_failure_without_new_revision(
    settings,
    publisher,
    remote,
):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    run_search_sync("backfill")
    deliver(publisher)
    SearchSyncState.objects.filter(pk=document.pk).update(
        last_error="SearchConnectionError",
    )
    assert run_search_sync("reconcile")["enqueued"] == 1
    deliver(publisher)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 1
    assert state.last_error == ""
    assert run_search_sync("reconcile")["enqueued"] == 0


def test_database_lease_excludes_manual_and_periodic_runs(settings, publisher):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with discovery_lease():
        with pytest.raises(SyncBusyError):
            run_search_sync("backfill")
        assert reconcile_search_index.apply().result == {"status": "busy"}
    assert not SearchSyncRun.objects.exists()
    publisher.assert_not_called()


def test_lease_excludes_a_runner_using_an_independent_database_connection(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True

    def competing_runner():
        try:
            with pytest.raises(SyncBusyError):
                run_search_sync("backfill")
        finally:
            connections.close_all()

    with discovery_lease(), ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(competing_runner).result(timeout=10)
    assert not SearchSyncRun.objects.exists()


def test_lost_lease_does_not_overwrite_checkpoint_and_can_be_resumed(
    settings,
    publisher,
):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True

    def steal_lease(**kwargs):
        SearchSyncLease.objects.filter(name=LEASE_NAME).update(
            owner=uuid.uuid4(),
            expires_at=timezone.now() + timedelta(minutes=5),
        )

    publisher.side_effect = steal_lease
    with pytest.raises(SyncBusyError):
        run_search_sync("backfill")
    run = SearchSyncRun.objects.get()
    assert run.cursor == run.examined == run.enqueued == 0
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1
    SearchSyncLease.objects.filter(name=LEASE_NAME).update(
        expires_at=timezone.now() - timedelta(seconds=1),
    )
    publisher.side_effect = None
    assert run_search_sync("backfill", resume=run.pk)["enqueued"] == 1
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1


def test_registration_failure_rolls_back_item_and_preserves_prior_checkpoint(settings):
    documents = DocumentFactory.create_batch(3)
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    schedule = reconciliation.schedule_document_search_sync

    def fail_second(document_id, **kwargs):
        schedule(document_id, **kwargs)
        if document_id == documents[1].pk:
            raise RuntimeError("do not persist exception details")

    with mock.patch.object(
        reconciliation,
        "schedule_document_search_sync",
        side_effect=fail_second,
    ):
        with pytest.raises(RuntimeError):
            run_search_sync("backfill", batch_size=3)
    run = SearchSyncRun.objects.get()
    assert run.status == "failed"
    assert run.last_error == "RuntimeError"
    assert run.cursor == documents[0].pk
    assert not SearchSyncState.objects.filter(pk=documents[1].pk).exists()
    assert run_search_sync("backfill", resume=run.pk)["enqueued"] == 3


def test_expired_lease_allows_restart_and_fences_old_owner(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with discovery_lease() as old_owner:
        SearchSyncLease.objects.filter(name=LEASE_NAME).update(
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        with discovery_lease() as new_owner:
            assert old_owner != new_owner
            with pytest.raises(SyncBusyError):
                reconciliation.renew_lease(old_owner)
        with pytest.raises(SyncBusyError):
            reconciliation.renew_lease(old_owner)


@mock.patch(
    "documents.search.remote.tasks.audit_search_index",
    return_value={"status": "completed"},
)
def test_periodic_task_is_bounded_and_resumes_one_run(
    remote_audit,
    settings,
    publisher,
):
    DocumentFactory.create_batch(5)
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_SYNC_BATCH_SIZE = 2
    first = reconcile_search_index.apply().result
    assert first["examined"] == 2
    assert first["status"] == "running"
    second = reconcile_search_index.apply().result
    assert second["run_id"] == first["run_id"]
    assert second["examined"] == 4
    third = reconcile_search_index.apply().result
    assert third["run_id"] == first["run_id"]
    assert third["examined"] == 5
    assert third["status"] == "completed"
    assert SearchSyncRun.objects.count() == 1
    assert publisher.call_count == 5


def test_beat_schedule_disabled_by_default_and_configurable(monkeypatch):
    monkeypatch.delenv("PAPERLESS_SEARCH_RECONCILE_TASK_CRON", raising=False)
    assert "Reconcile external search" not in parse_beat_schedule()
    monkeypatch.setenv("PAPERLESS_SEARCH_RECONCILE_TASK_CRON", "*/15 * * * *")
    entry = parse_beat_schedule()["Reconcile external search"]
    assert entry["task"] == "documents.tasks.reconcile_search_index"
    assert entry["schedule"].minute == {0, 15, 30, 45}
    assert entry["options"]["headers"] == {"trigger_source": "scheduled"}
    monkeypatch.setenv("PAPERLESS_SEARCH_RECONCILE_TASK_CRON", "disable")
    assert "Reconcile external search" not in parse_beat_schedule()


def test_feature_flag_stops_command_and_task_without_writes(publisher):
    with pytest.raises(CommandError, match="disabled"):
        call_command("search_index_sync", "backfill", skip_checks=True)
    assert reconcile_search_index.apply().result == {"status": "disabled"}
    assert not SearchSyncRun.objects.exists()
    assert not SearchSyncState.objects.exists()
    assert not SearchSyncLease.objects.exists()
    publisher.assert_not_called()


@pytest.mark.parametrize("operation", ["backfill", "reconcile"])
def test_management_command_json_summary_and_dry_run(operation, publisher):
    DocumentFactory()
    output = StringIO()
    call_command(
        "search_index_sync",
        operation,
        "--dry-run",
        "--batch-size",
        "1",
        stdout=output,
        skip_checks=True,
    )
    summary = json.loads(output.getvalue().splitlines()[-1])
    assert summary["candidates"] == 1
    assert summary["run_id"] is None
    assert not SearchSyncRun.objects.exists()
    publisher.assert_not_called()


def test_management_command_failure_and_resume(settings, publisher):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    publisher.side_effect = OperationalError("broker down")
    with pytest.raises(CommandError, match="Scheduling failed"):
        call_command(
            "search_index_sync",
            "backfill",
            skip_checks=True,
            stdout=StringIO(),
        )
    run = SearchSyncRun.objects.get()
    publisher.side_effect = None
    output = StringIO()
    call_command(
        "search_index_sync",
        "backfill",
        "--resume",
        str(run.pk),
        skip_checks=True,
        stdout=output,
    )
    summary = json.loads(output.getvalue().splitlines()[-1])
    assert summary["run_id"] == str(run.pk)
    assert summary["status"] == "completed"
    assert summary["enqueued"] == 1
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1


def test_invalid_resume_and_policy_are_rejected(settings):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    with pytest.raises(SyncRunError, match="does not exist"):
        run_search_sync("backfill", resume=uuid.uuid4())
    run = SearchSyncRun.objects.create(operation="reconcile")
    with pytest.raises(SyncRunError, match="does not match"):
        run_search_sync("backfill", resume=run.pk)
    with pytest.raises(CommandError, match="preserves"):
        call_command(
            "search_index_sync",
            "reconcile",
            "--resume",
            str(run.pk),
            "--retry-permanent",
            skip_checks=True,
        )
    run.status = "completed"
    run.save()
    with pytest.raises(SyncRunError, match="already completed"):
        run_search_sync("reconcile", resume=run.pk)


def test_broker_publication_is_outside_transaction_and_id_only(settings, publisher):
    document = DocumentFactory(content="never serialize OCR into a task")
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True

    def publish(**kwargs):
        assert not connection.in_atomic_block
        assert kwargs == {
            "args": (document.pk,),
            "retry": False,
            "kwargs": {"replay": True},
        }
        assert SearchSyncState.objects.get(pk=document.pk).source_version == 1

    publisher.side_effect = publish
    run_search_sync("backfill")


def test_run_migration_reverse_reapply_preserves_sync_state(settings):
    SearchSyncState.objects.create(
        document_id=1234,
        desired_operation="DELETE",
        payload_hash="",
        source_version=8,
    )
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([("documents", "0029_searchsyncstate_delete")])
        assert (
            SearchSyncRun._meta.db_table not in connection.introspection.table_names()
        )
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    assert SearchSyncLease._meta.db_table in connection.introspection.table_names()
    assert SearchSyncRun._meta.db_table in connection.introspection.table_names()
    assert SearchSyncState.objects.get(pk=1234).source_version == 8
