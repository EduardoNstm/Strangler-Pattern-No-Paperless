"""SEARCH lifecycle delivery with the real Django hooks, database and HTTP client."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

import httpx
import pytest
from django.db import connection
from django.db import transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from django_softdelete.managers import DeletedQuerySet
from django_softdelete.signals import post_restore
from django_softdelete.signals import post_soft_delete
from kombu.exceptions import OperationalError

from documents import bulk_edit
from documents.models import Document
from documents.models import SearchSyncState
from documents.search.remote.sync import schedule_document_search_deletion
from documents.search.remote.sync import search_sync_transaction
from documents.tasks import empty_trash
from documents.tasks import sync_document_to_search
from paperless.network import PinnedHostHTTPTransport
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import TagFactory
from paperless_testing.search_contract import completed_http_response

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def lifecycle_settings(settings, paperless_dirs, monkeypatch, httpx_mock):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_SERVICE_URL = "https://search.internal/"
    settings.SEARCH_SERVICE_TOKEN = "test-service-token"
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
    """Version-aware HTTP fake retaining tombstones, as required by the contract."""
    records = {}

    def receive(request):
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


def test_soft_delete_records_once_and_publishes_after_commit(
    publisher,
    django_capture_on_commit_callbacks,
    httpx_mock,
):
    document = DocumentFactory()
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with transaction.atomic():
            document.delete()
            state = SearchSyncState.objects.get(pk=document.pk)
            assert state.desired_operation == "DELETE"
            assert state.source_version == 2
            assert state.payload_hash == ""
            assert state.last_synced_version == 0
            publisher.assert_not_called()
            assert httpx_mock.get_requests() == []
    assert len(callbacks) == 2
    publisher.assert_called_once_with(args=(document.pk,), retry=False)
    assert Document.deleted_objects.filter(pk=document.pk).exists()


@pytest.mark.parametrize("method", ["queryset", "global", "bulk", "api"])
def test_batch_and_api_delete_record_each_root(method, admin_client, publisher):
    roots = DocumentFactory.create_batch(2)
    ids = [doc.pk for doc in roots]
    if method == "queryset":
        Document.objects.filter(pk__in=ids).delete()
    elif method == "global":
        Document.global_objects.filter(pk__in=ids).delete()
    elif method == "bulk":
        bulk_edit.delete(ids)
    else:
        for document_id in ids:
            assert (
                admin_client.delete(f"/api/documents/{document_id}/").status_code == 204
            )
    assert Document.deleted_objects.filter(pk__in=ids).count() == 2
    assert set(
        SearchSyncState.objects.values_list("desired_operation", "source_version"),
    ) == {
        ("DELETE", 2),
    }


@pytest.mark.parametrize(
    "method",
    ["instance", "active_queryset", "deleted_queryset", "global_queryset"],
)
def test_hard_delete_keeps_executable_tombstone(method, remote, httpx_mock):
    document = DocumentFactory()
    document_id = document.pk
    if method == "instance":
        document.hard_delete()
    elif method == "active_queryset":
        Document.objects.filter(pk=document_id).hard_delete()
    elif method == "deleted_queryset":
        document.delete()
        Document.deleted_objects.filter(pk=document_id).delete()
    else:
        Document.global_objects.filter(pk=document_id).hard_delete()
    assert not Document.global_objects.filter(pk=document_id).exists()
    sync_document_to_search(document_id)
    sync_document_to_search(document_id)
    assert remote[document_id] == {"operation": "DELETE", "version": 2, "payload": None}
    assert len(httpx_mock.get_requests()) == 1
    state = SearchSyncState.objects.get(pk=document_id)
    assert state.source_version == state.last_synced_version == 2
    assert state.last_synced_at is not None
    assert state.last_attempt_at is not None
    assert state.payload_hash == ""


def test_absent_document_and_repeated_deletions_use_same_revision(remote):
    schedule_document_search_deletion(9876)
    schedule_document_search_deletion(9876)
    sync_document_to_search(9876)
    schedule_document_search_deletion(9876)
    sync_document_to_search(9876)
    assert remote[9876]["version"] == 1
    assert SearchSyncState.objects.get(pk=9876).last_synced_version == 1


def test_repeated_soft_delete_and_trash_cleanup_reuse_delete_revision(remote):
    document = DocumentFactory()
    document.delete()
    sync_document_to_search(document.pk)
    document.delete()
    schedule_document_search_deletion(document.pk)
    empty_trash(doc_ids=[document.pk])
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 2
    assert not Document.global_objects.exists()


@pytest.mark.parametrize("hard", [False, True])
def test_rollback_preserves_document_and_previous_state(
    hard,
    publisher,
    django_capture_on_commit_callbacks,
):
    document = DocumentFactory()
    document_id = document.pk
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(ValueError), transaction.atomic():
            if hard:
                document.hard_delete()
            else:
                document.delete()
            assert (
                SearchSyncState.objects.get(pk=document_id).desired_operation
                == "DELETE"
            )
            raise ValueError("rollback")
    assert Document.objects.filter(pk=document_id).exists()
    assert SearchSyncState.objects.get(pk=document_id).source_version == 1
    assert SearchSyncState.objects.get(pk=document_id).desired_operation == "UPSERT"
    assert callbacks == []
    publisher.assert_not_called()


def test_delete_failure_rolls_back_versions_and_does_not_publish(
    publisher,
    django_capture_on_commit_callbacks,
):
    root = DocumentFactory()
    version = DocumentFactory(root_document=root, version_index=1)
    previous = SearchSyncState.objects.get(pk=root.pk).source_version

    def fail_root(sender, instance, **kwargs):
        if instance.pk == root.pk:
            assert Document.deleted_objects.filter(pk=version.pk).exists()
            raise ValueError("root hook failed")

    post_soft_delete.connect(fail_root, sender=Document, weak=False)
    try:
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            with pytest.raises(ValueError, match="root hook failed"):
                root.delete()
    finally:
        post_soft_delete.disconnect(fail_root, sender=Document)
    assert Document.objects.filter(pk__in=[root.pk, version.pk]).count() == 2
    assert SearchSyncState.objects.get(pk=root.pk).source_version == previous
    assert callbacks == []
    publisher.assert_not_called()


def test_broker_failure_keeps_delete_after_cleanup_and_allows_recovery(
    publisher,
    django_capture_on_commit_callbacks,
    remote,
):
    document = DocumentFactory()
    publisher.side_effect = OperationalError("broker unavailable")
    with django_capture_on_commit_callbacks(execute=True):
        document.delete()
    assert SearchSyncState.objects.get(pk=document.pk).last_error == "OperationalError"
    empty_trash(doc_ids=[document.pk])
    assert not Document.global_objects.exists()
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_error == ""
    assert state.last_synced_version == state.source_version == 2


@pytest.mark.parametrize("method", ["instance", "queryset", "global", "api", "signal"])
def test_restore_uses_new_revision_and_current_metadata(method, remote, admin_client):
    document = DocumentFactory(title="original", content="OCR")
    document.tags.add(TagFactory(name="restored tag"))
    document.delete()
    sync_document_to_search(document.pk)
    deleted_version = SearchSyncState.objects.get(pk=document.pk).source_version
    if method == "instance":
        document.restore(strict=False)
    elif method == "queryset":
        Document.deleted_objects.filter(pk=document.pk).restore(strict=False)
    elif method == "global":
        Document.global_objects.filter(pk=document.pk).restore(strict=False)
    elif method == "api":
        response = admin_client.post(
            "/api/trash/",
            {"action": "restore", "documents": [document.pk]},
            format="json",
        )
        assert response.status_code == 200
    else:
        # Exercise the official hook independently of Document.save().
        Document.deleted_objects.filter(pk=document.pk).update(deleted_at=None)
        post_restore.send(sender=Document, instance=document)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == deleted_version + 1
    assert state.desired_operation == "UPSERT"
    sync_document_to_search(document.pk)
    assert remote[document.pk]["payload"]["tag_ids"] == list(
        document.tags.values_list("pk", flat=True),
    )
    assert remote[document.pk]["payload"]["content"] == "OCR"
    document = Document.objects.get(pk=document.pk)
    document.title = "after restoration"
    document.save(update_fields=["title"])
    sync_document_to_search(document.pk)
    assert remote[document.pk]["version"] == deleted_version + 2
    assert remote[document.pk]["payload"]["title"] == "after restoration"


def test_restore_rollback_keeps_tombstone_and_discards_publication(
    django_capture_on_commit_callbacks,
    publisher,
):
    document = DocumentFactory()
    document.delete()
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(ValueError), transaction.atomic():
            document.restore(strict=False)
            raise ValueError
    assert Document.deleted_objects.filter(pk=document.pk).exists()
    assert SearchSyncState.objects.get(pk=document.pk).desired_operation == "DELETE"
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 2
    assert callbacks == []
    publisher.assert_not_called()


@pytest.mark.parametrize("bulk", [False, True])
def test_root_delete_and_restore_coalesce_version_hooks(bulk, remote):
    # A version may have a lower ID than the root after a merge.
    older = DocumentFactory(content="older OCR")
    root = DocumentFactory(content="original OCR")
    older.root_document = root
    older.version_index = 1
    older.save()
    newest = DocumentFactory(root_document=root, version_index=2, content="latest OCR")
    # The standalone row predates the merge. Only the root participates here.
    SearchSyncState.objects.filter(pk=older.pk).delete()
    before = SearchSyncState.objects.get(pk=root.pk).source_version
    if bulk:
        bulk_edit.delete([root.pk])
    else:
        root.delete()
    assert Document.deleted_objects.count() == 3
    assert SearchSyncState.objects.count() == 1
    state = SearchSyncState.objects.get(pk=root.pk)
    assert state.source_version == before + 1
    assert state.desired_operation == "DELETE"
    sync_document_to_search(root.pk)
    root = Document.deleted_objects.get(pk=root.pk)
    root.restore(strict=False)
    assert Document.objects.count() == 3
    assert SearchSyncState.objects.get(pk=root.pk).source_version == before + 2
    sync_document_to_search(root.pk)
    assert remote[root.pk]["payload"]["content"] == newest.content
    assert set(remote) == {root.pk}


@pytest.mark.parametrize("hard", [False, True])
@pytest.mark.parametrize("newest", [False, True])
def test_version_removal_only_updates_root_effective_content(hard, newest, remote):
    root = DocumentFactory(content="original OCR")
    older = DocumentFactory(root_document=root, version_index=1, content="older OCR")
    latest = DocumentFactory(root_document=root, version_index=2, content="latest OCR")
    sync_document_to_search(root.pk)
    before = SearchSyncState.objects.get(pk=root.pk).source_version
    selected = latest if newest else older
    if hard:
        selected.hard_delete()
    else:
        selected.delete()
    sync_document_to_search(root.pk)
    assert Document.objects.filter(pk=root.pk).exists()
    assert SearchSyncState.objects.count() == 1
    assert SearchSyncState.objects.get(pk=root.pk).source_version == before + int(
        newest,
    )
    assert remote[root.pk]["operation"] == "PUT"
    assert remote[root.pk]["payload"]["content"] == (
        "older OCR" if newest else "latest OCR"
    )


def test_restoration_leaves_independently_deleted_versions_in_trash(remote):
    root = DocumentFactory(content="original OCR")
    DocumentFactory(root_document=root, version_index=1, content="restored OCR")
    removed = DocumentFactory(
        root_document=root,
        version_index=2,
        content="removed OCR",
    )
    removed.delete()
    root.delete()
    root.restore(strict=False)
    sync_document_to_search(root.pk)
    assert Document.deleted_objects.filter(pk=removed.pk).exists()
    assert remote[root.pk]["payload"]["content"] == "restored OCR"


def test_version_restore_reindexes_root(remote):
    root = DocumentFactory(content="original OCR")
    version = DocumentFactory(
        root_document=root,
        version_index=1,
        content="version OCR",
    )
    version.delete()
    sync_document_to_search(root.pk)
    version.restore(strict=False)
    sync_document_to_search(root.pk)
    assert remote[root.pk]["payload"]["content"] == "version OCR"
    assert SearchSyncState.objects.count() == 1


def test_empty_trash_uses_bounded_batches_and_preserves_all_tombstones():
    documents = [
        Document(checksum=f"trash-{i}", deleted_at=timezone.now()) for i in range(501)
    ]
    Document.objects.bulk_create(documents)
    batch_sizes = []
    original_delete = DeletedQuerySet.delete

    def delete_batch(queryset):
        batch_sizes.append(queryset.count())
        return original_delete(queryset)

    with mock.patch(
        "documents.tasks.cleanup_document_deletion",
        new=lambda **kwargs: None,
    ):
        with mock.patch.object(
            DeletedQuerySet,
            "delete",
            autospec=True,
            side_effect=delete_batch,
        ):
            empty_trash(doc_ids=[doc.pk for doc in documents])
    assert batch_sizes == [500, 1]
    assert not Document.global_objects.exists()
    assert SearchSyncState.objects.filter(desired_operation="DELETE").count() == 501


@pytest.mark.django_db(transaction=True)
def test_expired_trash_cleanup_preserves_files_until_hard_delete(
    paperless_dirs,
    remote,
):
    document = DocumentFactory(mime_type="application/pdf")
    document.source_path.parent.mkdir(parents=True, exist_ok=True)
    document.source_path.write_bytes(b"original document")
    document.delete()
    assert document.source_path.exists()
    # Only expired rows are selected by the scheduled task.
    empty_trash()
    assert Document.deleted_objects.filter(pk=document.pk).exists()
    Document.deleted_objects.filter(pk=document.pk).update(
        deleted_at=timezone.now() - timedelta(days=31),
    )
    empty_trash()
    assert not document.source_path.exists()
    assert not Document.global_objects.exists()
    sync_document_to_search(document.pk)
    assert remote[document.pk]["operation"] == "DELETE"


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_delete_transient_http_errors_retry_and_remain_pending(status, httpx_mock):
    document = DocumentFactory()
    document.delete()
    httpx_mock.add_response(status_code=status, is_reusable=True)
    result = sync_document_to_search.apply(args=(document.pk,))
    assert result.failed()
    requests = httpx_mock.get_requests()
    assert len(requests) == 6
    assert all(
        request.method == "DELETE" and request.url.params["source_version"] == "2"
        for request in requests
    )
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.desired_operation == "DELETE"
    assert state.source_version == 2
    assert state.last_synced_version == 0
    assert state.last_error


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
def test_delete_transport_failures_retry_with_bounded_backoff(error, httpx_mock):
    document = DocumentFactory()
    document.delete()
    httpx_mock.add_exception(error("unavailable"), is_reusable=True)
    with mock.patch(
        "celery.app.autoretry.get_exponential_backoff_interval",
        return_value=1,
    ) as backoff:
        result = sync_document_to_search.apply(args=(document.pk,))
    assert result.failed()
    assert len(httpx_mock.get_requests()) == 6
    assert [call.kwargs["retries"] for call in backoff.call_args_list] == list(range(6))
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 0


@pytest.mark.parametrize(
    "status,category",
    [
        (401, "SearchAuthenticationError"),
        (403, "SearchAuthorizationError"),
        (404, "SearchNotFoundError"),
        (409, "SearchVersionConflictError"),
        (422, "SearchContractError"),
    ],
)
def test_delete_permanent_http_failures_keep_tombstone(status, category, httpx_mock):
    document = DocumentFactory()
    document_id = document.pk
    document.hard_delete()
    httpx_mock.add_response(status_code=status)
    result = sync_document_to_search.apply(args=(document_id,))
    assert result.successful()
    assert len(httpx_mock.get_requests()) == 1
    state = SearchSyncState.objects.get(pk=document_id)
    assert state.last_synced_version == 0
    assert state.last_error == category
    assert state.desired_operation == "DELETE"


@pytest.mark.parametrize(
    "receipt",
    ["accepted", "wrong_version", "wrong_id", "invalid"],
)
def test_delete_requires_valid_completed_confirmation(receipt, httpx_mock):
    document = DocumentFactory()
    document.delete()
    body = {"document_id": document.pk, "version": 2}
    if receipt == "wrong_version":
        body["version"] = 1
    elif receipt == "wrong_id":
        body["document_id"] = document.pk + 1
    elif receipt == "invalid":
        body = {"ok": True}
    httpx_mock.add_response(
        status_code=202 if receipt == "accepted" else 200,
        json=body,
        is_reusable=True,
    )
    result = sync_document_to_search.apply(args=(document.pk,))
    assert result.successful()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_synced_version == 0
    assert state.last_synced_at is None
    assert state.last_error


def test_delete_204_confirms_completion(httpx_mock):
    document = DocumentFactory()
    document.delete()
    httpx_mock.add_response(status_code=204)
    sync_document_to_search(document.pk)
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 2


def test_flag_off_disables_lifecycle_state_publication_and_http(
    settings,
    publisher,
    httpx_mock,
):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    document = DocumentFactory()
    document.delete()
    document.restore(strict=False)
    document_id = document.pk
    document.hard_delete()
    schedule_document_search_deletion(document_id)
    sync_document_to_search(document_id)
    assert not SearchSyncState.objects.exists()
    publisher.assert_not_called()
    assert httpx_mock.get_requests() == []


def test_worker_respects_flag_after_delete_is_scheduled(settings, httpx_mock):
    document = DocumentFactory()
    document.delete()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.desired_operation == "DELETE"
    assert state.last_synced_version == 0
    assert httpx_mock.get_requests() == []


def test_delayed_upsert_tasks_deliver_current_delete_instead(remote, httpx_mock):
    document = DocumentFactory()
    document.title = "updated before delete"
    document.save(update_fields=["title"])
    document.delete()
    sync_document_to_search(document.pk)
    sync_document_to_search(document.pk)
    assert len(httpx_mock.get_requests()) == 1
    assert remote[document.pk]["operation"] == "DELETE"
    assert remote[document.pk]["version"] == 3


@pytest.mark.django_db(transaction=True)
def test_search_outage_does_not_block_trash_cleanup_and_can_recover(
    publisher,
    httpx_mock,
):
    document = DocumentFactory()
    publisher.side_effect = lambda args, **kwargs: sync_document_to_search.apply(
        args=args,
    )

    def unavailable(request):
        assert not connection.in_atomic_block
        return httpx.Response(503)

    httpx_mock.add_callback(unavailable, is_reusable=True)
    document.delete()
    empty_trash(doc_ids=[document.pk])
    assert not Document.global_objects.exists()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 2
    assert state.last_synced_version == 0
    assert state.last_error == "SearchUnavailableError"
    httpx_mock.add_response(status_code=204)
    from django.core.management import call_command

    call_command("search_retry", document.pk, expected_version=2)
    sync_document_to_search(document.pk)
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 2


@pytest.mark.django_db(transaction=True)
def test_committed_create_delete_restore_and_cleanup_over_http(
    remote,
    publisher,
    httpx_mock,
):
    publisher.side_effect = lambda args, **kwargs: sync_document_to_search.apply(
        args=args,
        throw=True,
    )
    with search_sync_transaction():
        document = DocumentFactory(content="persisted OCR")
        assert httpx_mock.get_requests() == []
    assert remote[document.pk]["operation"] == "PUT"
    with transaction.atomic():
        document.delete()
        assert remote[document.pk]["operation"] == "PUT"
    assert remote[document.pk]["operation"] == "DELETE"
    with transaction.atomic():
        document.restore(strict=False)
        assert remote[document.pk]["operation"] == "DELETE"
    assert remote[document.pk]["operation"] == "PUT"
    assert remote[document.pk]["version"] == 3
    document.delete()
    empty_trash(doc_ids=[document.pk])
    assert not Document.global_objects.exists()
    assert remote[document.pk]["operation"] == "DELETE"
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 4


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stale", ["upsert", "delete"])
def test_inflight_old_operation_cannot_overwrite_newer_state(stale, httpx_mock):
    document = DocumentFactory(content="OCR")
    if stale == "delete":
        document.delete()
    records = {}
    arrived = []
    interleaved = False

    def receive(request):
        nonlocal interleaved
        # Worker snapshot locks and deletion/restore transactions ended before HTTP.
        assert not connection.in_atomic_block
        payload = json.loads(request.content) if request.method == "PUT" else None
        version = (
            payload["source_version"]
            if payload
            else int(request.url.params["source_version"])
        )
        if not interleaved:
            interleaved = True
            if stale == "upsert":
                document.title = "new title"
                document.save(update_fields=["title"])
                document.delete()
            else:
                document.restore(strict=False)
            sync_document_to_search(document.pk)
        arrived.append((request.method, version))
        if records and records["version"] > version:
            return httpx.Response(409)
        records.update(version=version, operation=request.method)
        return completed_http_response(request)

    httpx_mock.add_callback(receive, is_reusable=True)
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 3
    assert state.last_error == ""
    assert arrived == (
        [("DELETE", 3), ("PUT", 1)]
        if stale == "upsert"
        else [("PUT", 3), ("DELETE", 2)]
    )
    assert records["operation"] == ("DELETE" if stale == "upsert" else "PUT")


@pytest.mark.django_db(transaction=True)
def test_delete_success_does_not_acknowledge_pending_restore(httpx_mock):
    document = DocumentFactory()
    document.delete()

    def receive(request):
        document.restore(strict=False)
        return completed_http_response(request)

    httpx_mock.add_callback(receive)
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.desired_operation == "UPSERT"
    assert state.source_version == 3
    assert state.last_synced_version == 0


@pytest.mark.django_db(transaction=True)
def test_delete_migration_preserves_tombstones_on_reverse_and_reapply():
    schedule_document_search_deletion(9876)
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([("documents", "0028_searchsyncstate")])
        historical = executor.loader.project_state(
            [("documents", "0028_searchsyncstate")],
        ).apps.get_model("documents", "SearchSyncState")
        assert historical.objects.get(pk=9876).desired_operation == "DELETE"
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    field = (
        executor.loader.project_state()
        .apps.get_model("documents", "SearchSyncState")
        ._meta.get_field("desired_operation")
    )
    assert ("DELETE", "Delete") in field.choices
    assert SearchSyncState.objects.get(pk=9876).source_version == 1
