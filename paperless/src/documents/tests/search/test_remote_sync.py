from __future__ import annotations

import json
from datetime import UTC
from datetime import datetime
from datetime import time
from unittest import mock

import httpx
import pytest
from django.db import connection
from django.db import transaction
from django.db.migrations.executor import MigrationExecutor
from kombu.exceptions import OperationalError
from pydantic import ValidationError

from documents import bulk_edit
from documents.models import Document
from documents.models import SearchSyncState
from documents.models import Workflow
from documents.models import WorkflowAction
from documents.models import WorkflowTrigger
from documents.search.remote.exceptions import SearchAuthenticationError
from documents.search.remote.exceptions import SearchAuthorizationError
from documents.search.remote.exceptions import SearchConfigurationError
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchVersionConflictError
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.schemas import IndexResult
from documents.search.remote.sync import schedule_document_search_sync
from documents.search.remote.sync import search_payload_hash
from documents.search.remote.sync import search_sync_transaction
from documents.signals import document_consumption_finished
from documents.signals import document_updated
from documents.signals.handlers import run_workflows
from documents.tasks import bulk_update_documents
from documents.tasks import sync_document_to_search
from documents.tasks import update_document_content_maybe_archive_file
from paperless.network import PinnedHostHTTPTransport
from paperless_testing.factories import CorrespondentFactory
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import DocumentTypeFactory
from paperless_testing.factories import TagFactory
from paperless_testing.factories import UserFactory
from paperless_testing.search_contract import completed_http_response
from paperless_testing.search_contract import completed_receipt

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def integration_settings(settings, paperless_dirs):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    settings.SEARCH_SERVICE_URL = "https://search.internal/"
    settings.SEARCH_SERVICE_TOKEN = "test-service-token"
    settings.CHANNEL_LAYERS = {
        "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
    }


@pytest.fixture(autouse=True)
def publisher():
    with mock.patch.object(sync_document_to_search, "apply_async") as publish:
        yield publish


@pytest.fixture
def upsert():
    with mock.patch("documents.search.remote.tasks.SearchClient") as client:
        operation = client.return_value.__enter__.return_value.upsert_document
        operation.side_effect = completed
        yield operation


def completed(document_id, payload):
    return IndexResult(
        **completed_receipt(document_id, payload),
        status_code=200,
        request_id=None,
    )


@pytest.fixture
def http_transport(monkeypatch):
    monkeypatch.setattr(
        PinnedHostHTTPTransport,
        "handle_request",
        httpx.HTTPTransport.handle_request,
    )


@pytest.mark.parametrize("content", ["", "OCR pesquisável com acentuação"])
def test_maps_persisted_document(content):
    document = DocumentFactory(content=content)
    payload = document_to_search_payload(document, source_version=7)
    assert "document_id" not in payload.model_dump()
    assert payload.source_version == 7
    assert payload.content == content
    assert payload.title == document.title
    assert payload.created_at == datetime.combine(
        document.created,
        time.min,
        tzinfo=UTC,
    )
    assert payload.modified_at == document.modified
    assert payload.correspondent_id is None
    assert payload.document_type_id is None
    assert payload.tag_ids == []


def test_maps_contract_names_and_optional_metadata():
    document = DocumentFactory(
        correspondent=CorrespondentFactory(name="Equipe"),
        document_type=DocumentTypeFactory(name="Relatório"),
        owner=UserFactory(),
    )
    document.tags.add(TagFactory(name="z"), TagFactory(name="a"))
    payload = document_to_search_payload(document, source_version=2)
    assert payload.correspondent_id == document.correspondent_id
    assert payload.document_type_id == document.document_type_id
    assert payload.owner_id == document.owner_id
    assert payload.tag_ids == sorted(document.tags.values_list("pk", flat=True))
    assert set(payload.model_dump()) == {
        "public_metadata",
        "source_version",
        "owner_id",
        "title",
        "content",
        "created_at",
        "modified_at",
        "correspondent_id",
        "document_type_id",
        "tag_ids",
    }


def test_versions_use_root_metadata_and_latest_effective_content():
    root = DocumentFactory(
        title="Root",
        content="original",
        correspondent=CorrespondentFactory(),
        document_type=DocumentTypeFactory(),
        owner=UserFactory(),
    )
    newest = DocumentFactory(
        root_document=root,
        version_index=8,
        title="Internal",
        content="new OCR",
    )
    DocumentFactory(root_document=root, version_index=2, content="older OCR")
    root.tags.add(TagFactory(name="root tag"))
    newest.tags.add(TagFactory(name="internal tag"))
    for document in (root, newest):
        payload = document_to_search_payload(document, source_version=4)
        assert "document_id" not in payload.model_dump()
        assert payload.title == "Root"
        assert payload.content == "new OCR"
        assert payload.tag_ids == list(root.tags.values_list("pk", flat=True))
        assert payload.owner_id == root.owner_id
        assert payload.correspondent_id == root.correspondent_id
        assert payload.document_type_id == root.document_type_id
        assert payload.modified_at == root.modified
        assert payload.created_at.date() == root.created
    assert list(SearchSyncState.objects.values_list("document_id", flat=True)) == [
        root.pk,
    ]


def test_empty_latest_version_preserves_empty_effective_content():
    root = DocumentFactory(content="old OCR")
    DocumentFactory(root_document=root, version_index=1, content="")
    assert document_to_search_payload(root, 1).content == ""


def test_repeated_event_is_deduplicated(django_capture_on_commit_callbacks, publisher):
    with django_capture_on_commit_callbacks(execute=True):
        document = DocumentFactory()
        schedule_document_search_sync(document.pk)
        schedule_document_search_sync(document.pk)
        document_updated.send(sender=None, document=document)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 1
    assert publisher.call_count == 1
    publisher.assert_called_once_with(args=(document.pk,), retry=False)


def test_transaction_groups_intermediate_saves_and_tags(publisher):
    with search_sync_transaction():
        document = DocumentFactory(title="intermediate")
        document.title = "final"
        document.save()
        document.tags.add(TagFactory(name="final tag"))
        assert not SearchSyncState.objects.exists()
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1
    publisher.assert_not_called()


def test_commit_defers_publication(django_capture_on_commit_callbacks, publisher):
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with transaction.atomic():
            document = DocumentFactory()
            assert SearchSyncState.objects.filter(pk=document.pk).exists()
            publisher.assert_not_called()
    assert len(callbacks) == 2
    publisher.assert_called_once_with(args=(document.pk,), retry=False)


def test_rollback_discards_state_and_publication(
    django_capture_on_commit_callbacks,
    publisher,
):
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(ValueError, match="rollback"), transaction.atomic():
            DocumentFactory()
            raise ValueError("rollback")
    assert not SearchSyncState.objects.exists()
    assert not Document.objects.exists()
    assert callbacks == []
    publisher.assert_not_called()


def test_nested_rollback_discards_pending_ids():
    with search_sync_transaction():
        kept = DocumentFactory()
        with pytest.raises(ValueError), search_sync_transaction():
            DocumentFactory()
            raise ValueError
    assert list(SearchSyncState.objects.values_list("document_id", flat=True)) == [
        kept.pk,
    ]


def test_disabled_integration(settings, publisher, upsert):
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    document = DocumentFactory()
    document.tags.add(TagFactory())
    schedule_document_search_sync(document.pk)
    sync_document_to_search(document.pk)
    assert not SearchSyncState.objects.exists()
    publisher.assert_not_called()
    upsert.assert_not_called()


def test_publication_respects_flag_changed_before_commit(
    settings,
    publisher,
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        document = DocumentFactory()
        settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    publisher.assert_not_called()
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 0


def test_worker_respects_flag_after_scheduling(settings, upsert):
    document = DocumentFactory()
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    sync_document_to_search(document.pk)
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 0
    upsert.assert_not_called()


def test_pending_snapshot_changed_while_disabled_gets_a_new_revision(settings, upsert):
    document = DocumentFactory(title="before disable")
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = False
    document.title = "after disable"
    document.save(update_fields=["title"])
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1
    settings.SEARCH_EXTERNAL_INDEXING_ENABLED = True
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 2
    assert upsert.call_args.args[1].source_version == 2
    assert upsert.call_args.args[1].title == "after disable"


@pytest.mark.parametrize(
    "field,value",
    [("title", "new title"), ("content", "new OCR")],
)
def test_document_save_records_indexable_updates(field, value, upsert):
    document = DocumentFactory()
    setattr(document, field, value)
    document.save(update_fields=[field])
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 2
    sync_document_to_search(document.pk)
    assert getattr(upsert.call_args.args[1], field) == value


def test_api_edits_schedule_one_final_revision(
    admin_client,
    upsert,
    publisher,
    django_capture_on_commit_callbacks,
):
    document = DocumentFactory(title="before API")
    tag = TagFactory(name="API tag")
    with django_capture_on_commit_callbacks(execute=True):
        response = admin_client.patch(
            f"/api/documents/{document.pk}/",
            {"title": "API title", "content": "API OCR", "tags": [tag.pk]},
            format="json",
        )
    assert response.status_code == 200
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 2
    publisher.assert_called_once_with(args=(document.pk,), retry=False)
    sync_document_to_search(document.pk)
    payload = upsert.call_args.args[1]
    assert payload.title == "API title"
    assert payload.content == "API OCR"
    assert payload.tag_ids == [tag.pk]


def test_monotonic_revisions_do_not_depend_on_modified():
    document = DocumentFactory()
    modified = document.modified
    for number in range(5):
        document.title = f"revision {number}"
        document.save(update_fields=["title"])
    state = SearchSyncState.objects.get(pk=document.pk)
    document.refresh_from_db()
    assert state.source_version == 6
    assert document.modified == modified


def test_tag_add_remove_clear_and_reverse_changes():
    document = DocumentFactory()
    tag = TagFactory()
    document.tags.add(tag)
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 2
    document.tags.add(tag)
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 2
    document.tags.remove(tag)
    tag.documents.add(document)
    tag.documents.clear()
    document.tags.add(tag)
    document.tags.clear()
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 7


def test_rename_after_reverse_clear_uses_current_documents():
    first = DocumentFactory()
    second = DocumentFactory()
    tag = TagFactory()
    tag.documents.add(first)
    tag.documents.clear()
    tag.documents.add(second)
    tag.name = "renamed"
    tag.save()
    assert SearchSyncState.objects.get(pk=second.pk).source_version == 3


@pytest.mark.parametrize(
    "factory,field",
    [
        (TagFactory, "tags"),
        (CorrespondentFactory, "correspondent"),
        (DocumentTypeFactory, "document_type"),
    ],
)
def test_related_renames_keep_revision_and_deletion_updates_ids(factory, field, upsert):
    related = factory(name="before")
    document = DocumentFactory()
    if field == "tags":
        document.tags.add(related)
    else:
        setattr(document, field, related)
        document.save(update_fields=[field])
    version = SearchSyncState.objects.get(pk=document.pk).source_version
    related.name = "after"
    related.save()
    assert SearchSyncState.objects.get(pk=document.pk).source_version == version + 1
    related.delete()
    assert SearchSyncState.objects.get(pk=document.pk).source_version == version + 2
    sync_document_to_search(document.pk)
    assert getattr(
        upsert.call_args.args[1],
        {
            "tags": "tag_ids",
            "correspondent": "correspondent_id",
            "document_type": "document_type_id",
        }.get(field, field),
    ) == ([] if field == "tags" else None)


def test_owner_is_included_by_search_contract(upsert):
    document = DocumentFactory()
    document.owner = UserFactory()
    document.save(update_fields=["owner", "modified"])
    sync_document_to_search(document.pk)
    assert upsert.call_args.args[1].owner_id == document.owner_id
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 2


@pytest.mark.parametrize(
    "operation",
    ["correspondent", "document_type", "add_tag", "remove_tag", "modify_tags", "owner"],
)
def test_bulk_edits_persist_desired_state_before_legacy_task(operation, upsert):
    document = DocumentFactory()
    tag = TagFactory(name="bulk tag")
    if operation == "remove_tag":
        document.tags.add(tag)
    version = SearchSyncState.objects.get(pk=document.pk).source_version
    with mock.patch("documents.bulk_edit.bulk_update_documents.apply_async") as legacy:
        if operation == "correspondent":
            bulk_edit.set_correspondent([document.pk], CorrespondentFactory().pk)
        elif operation == "document_type":
            bulk_edit.set_document_type([document.pk], DocumentTypeFactory().pk)
        elif operation == "add_tag":
            bulk_edit.add_tag([document.pk], tag.pk)
        elif operation == "remove_tag":
            bulk_edit.remove_tag([document.pk], tag.pk)
        elif operation == "modify_tags":
            bulk_edit.modify_tags([document.pk], [tag.pk], [])
        else:
            bulk_edit.set_permissions([document.pk], {}, owner=UserFactory())
        legacy.assert_called_once()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == version + 1
    sync_document_to_search(document.pk)
    assert state.document_id == upsert.call_args.args[0]


def test_bulk_task_runs_workflows_before_external_snapshot(upsert):
    document = DocumentFactory()
    with mock.patch("documents.signals.handlers.run_workflows_updated"):
        bulk_update_documents([document.pk])
    sync_document_to_search(document.pk)
    assert upsert.call_args.args[1].title == document.title


@pytest.mark.parametrize(
    "trigger_type",
    [
        WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED,
        WorkflowTrigger.WorkflowTriggerType.DOCUMENT_UPDATED,
        WorkflowTrigger.WorkflowTriggerType.SCHEDULED,
    ],
)
def test_workflows_sync_final_metadata(trigger_type, upsert):
    tag = TagFactory(name="workflow tag")
    trigger = WorkflowTrigger.objects.create(type=trigger_type)
    action = WorkflowAction.objects.create(assign_title="Workflow title")
    action.assign_tags.add(tag)
    workflow = Workflow.objects.create(name="Search workflow", order=0)
    workflow.triggers.add(trigger)
    workflow.actions.add(action)
    with search_sync_transaction():
        document = DocumentFactory(title="initial")
        if trigger_type == WorkflowTrigger.WorkflowTriggerType.DOCUMENT_ADDED:
            document_consumption_finished.send(sender=None, document=document)
        elif trigger_type == WorkflowTrigger.WorkflowTriggerType.DOCUMENT_UPDATED:
            document_updated.send(sender=None, document=document)
        else:
            run_workflows(
                trigger_type=trigger_type,
                document=document,
                workflow_to_run=workflow,
            )
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 1
    sync_document_to_search(document.pk)
    assert upsert.call_args.args[1].title == "Workflow title"
    assert upsert.call_args.args[1].tag_ids == [tag.pk]


def test_merge_as_versions_syncs_only_logical_root(upsert):
    root = DocumentFactory(content="original")
    source = DocumentFactory(content="merged OCR")
    with mock.patch("documents.bulk_edit.bulk_update_documents.apply_async"):
        bulk_edit.merge_as_versions([root.pk, source.pk], root_document_id=root.pk)
    sync_document_to_search(source.pk)
    upsert.assert_not_called()
    sync_document_to_search(root.pk)
    assert upsert.call_args.args[0] == root.pk
    assert upsert.call_args.args[1].content == "merged OCR"


def test_reprocess_records_persisted_ocr_inside_transaction(paperless_dirs, upsert):
    document = DocumentFactory(mime_type="application/pdf", content="before OCR")
    thumb = paperless_dirs.scratch_dir / "thumbnail.webp"
    thumb.write_bytes(b"thumbnail")
    with mock.patch("documents.tasks.get_parser_registry") as registry:
        parser = registry.return_value.get_parser_for_file.return_value.return_value.__enter__.return_value
        parser.get_text.return_value = "reprocessed OCR"
        parser.get_thumbnail.return_value = thumb
        parser.get_archive_path.return_value = None
        parser.can_produce_archive = False
        with mock.patch(
            "documents.tasks._read_barcodes_for_reprocess",
            return_value=None,
        ):
            update_document_content_maybe_archive_file(document.pk)
    assert SearchSyncState.objects.get(pk=document.pk).source_version == 2
    sync_document_to_search(document.pk)
    assert upsert.call_args.args[1].content == "reprocessed OCR"


def test_worker_records_confirmed_success_and_skips_duplicate_tasks(upsert):
    document = DocumentFactory()
    sync_document_to_search(document.pk)
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_synced_version == state.source_version == 1
    assert state.last_synced_at is not None
    assert state.last_attempt_at is not None
    assert state.last_error == ""
    upsert.assert_called_once()


@pytest.mark.parametrize("legacy_hash", [False, True])
def test_retries_use_same_durable_revision_and_canonical_hash(legacy_hash, upsert):
    document = DocumentFactory()
    if legacy_hash:
        SearchSyncState.objects.filter(pk=document.pk).update(
            payload_hash="old-contract-hash",
        )
    upsert.side_effect = SearchResponseError()
    from django.core.management import call_command

    for _ in range(3):
        state = SearchSyncState.objects.get(pk=document.pk)
        if state.blocked_reason:
            call_command(
                "search_retry", document.pk, expected_version=state.source_version,
            )
        sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 1 + legacy_hash
    assert state.last_synced_version == 0
    assert [call.args[1].source_version for call in upsert.call_args_list] == [
        state.source_version,
    ] * 3
    assert state.payload_hash == search_payload_hash(
        document.pk,
        document_to_search_payload(document, state.source_version),
    )
    upsert.side_effect = completed
    call_command("search_retry", document.pk, expected_version=state.source_version)
    sync_document_to_search(document.pk)
    state.refresh_from_db()
    assert state.last_synced_version == state.source_version == 1 + legacy_hash


@pytest.mark.parametrize(
    "changes",
    [
        {"payload_checksum": "0" * 64},
        {"index_generation": None},
        {"status": "accepted"},
        {"status_code": 202},
        {"source_version": 99},
    ],
)
def test_worker_rejects_incompatible_confirmation(changes, upsert):
    document = DocumentFactory()
    upsert.side_effect = lambda document_id, payload: completed(
        document_id,
        payload,
    ).model_copy(update=changes)
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_synced_version == 0
    assert state.last_synced_at is None
    assert state.last_error == "SearchResponseError"


@pytest.mark.parametrize(
    "error",
    [
        SearchContractError,
        SearchAuthenticationError,
        SearchAuthorizationError,
        SearchResponseError,
        SearchConfigurationError,
        SearchVersionConflictError,
    ],
)
def test_permanent_failures_remain_pending_without_retry(error, upsert):
    document = DocumentFactory()
    upsert.side_effect = error()
    result = sync_document_to_search.apply(args=(document.pk,))
    assert result.successful()
    upsert.assert_called_once()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_synced_version == 0
    assert state.last_error == error.__name__


def test_invalid_payload_records_permanent_failure(upsert):
    document = DocumentFactory()
    with pytest.raises(ValidationError) as invalid:
        document_to_search_payload(document, source_version=0)
    with mock.patch(
        "documents.search.remote.tasks.document_to_search_payload",
        side_effect=invalid.value,
    ):
        sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_error == "SearchContractError"
    assert state.last_synced_version == 0
    assert state.last_attempt_at is not None
    upsert.assert_not_called()


def test_missing_sync_state_is_skipped(upsert):
    document = DocumentFactory()
    SearchSyncState.objects.filter(pk=document.pk).delete()
    sync_document_to_search(document.pk)
    upsert.assert_not_called()


def test_mismatched_receipt_is_not_acknowledged(upsert):
    document = DocumentFactory()
    upsert.side_effect = lambda document_id, payload: completed(
        document_id,
        payload.model_copy(update={"source_version": 99}),
    )
    sync_document_to_search(document.pk)
    assert (
        SearchSyncState.objects.get(pk=document.pk).last_error == "SearchResponseError"
    )


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_transient_http_errors_have_bounded_retries(status, httpx_mock, http_transport):
    document = DocumentFactory()
    httpx_mock.add_response(status_code=status, is_reusable=True)
    result = sync_document_to_search.apply(args=(document.pk,))
    assert result.failed()
    assert len(httpx_mock.get_requests()) == 6
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 0


@pytest.mark.parametrize(
    "exception",
    [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError],
)
def test_transport_failures_retry_with_exponential_backoff(
    exception,
    httpx_mock,
    http_transport,
):
    document = DocumentFactory()
    httpx_mock.add_exception(exception("transport failure"), is_reusable=True)
    with mock.patch(
        "celery.app.autoretry.get_exponential_backoff_interval",
        return_value=1,
    ) as backoff:
        result = sync_document_to_search.apply(args=(document.pk,))
    assert result.failed()
    assert len(httpx_mock.get_requests()) == 6
    assert [call.kwargs["retries"] for call in backoff.call_args_list] == list(range(6))
    assert all(call.kwargs["full_jitter"] for call in backoff.call_args_list)
    state = SearchSyncState.objects.get(pk=document.pk)
    expected = (
        SearchConnectionError
        if exception in (httpx.ConnectError, httpx.RemoteProtocolError)
        else SearchTimeoutError
    )
    assert state.last_error == expected.__name__
    assert state.last_synced_version == 0


@pytest.mark.parametrize("status", [409, 422, 401, 403])
def test_permanent_http_failures_are_not_retried(status, httpx_mock, http_transport):
    document = DocumentFactory()
    httpx_mock.add_response(status_code=status)
    result = sync_document_to_search.apply(args=(document.pk,))
    assert result.successful()
    assert len(httpx_mock.get_requests()) == 1
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_synced_version == 0
    assert state.last_error


def test_accepted_response_is_not_recorded_as_completed(httpx_mock, http_transport):
    document = DocumentFactory()
    httpx_mock.add_response(
        status_code=202,
        json={"document_id": document.pk, "version": 1},
        is_reusable=True,
    )
    result = sync_document_to_search.apply(args=(document.pk,))
    assert result.successful()
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_error == "SearchResponseError"
    assert state.last_synced_version == 0
    assert state.last_synced_at is None


@pytest.mark.django_db(transaction=True)
def test_older_completion_cannot_overwrite_newer_acknowledgement(upsert):
    document = DocumentFactory(title="v1")
    received = []

    def interleave(document_id, payload):
        assert not connection.in_atomic_block
        received.append(payload.source_version)
        if payload.source_version == 1:
            document.title = "v2"
            document.save(update_fields=["title"])
            sync_document_to_search(document.pk)
        return completed(document_id, payload)

    upsert.side_effect = interleave
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert received == [1, 2]
    assert state.source_version == state.last_synced_version == 2


def test_old_success_keeps_newer_revision_pending(upsert):
    document = DocumentFactory()

    def update_during_http(document_id, payload):
        document.title = "newer"
        document.save(update_fields=["title"])
        return completed(document_id, payload)

    upsert.side_effect = update_during_http
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 2
    assert state.last_synced_version == 0


def test_obsolete_conflict_does_not_mark_newer_state_failed(upsert):
    document = DocumentFactory()

    def conflict(document_id, payload):
        document.title = "newer"
        document.save(update_fields=["title"])
        raise SearchVersionConflictError(status_code=409)

    upsert.side_effect = conflict
    sync_document_to_search(document.pk)
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == 2
    assert state.last_synced_version == 0
    assert state.last_error == ""


def test_delayed_tasks_load_latest_revision(upsert):
    document = DocumentFactory()
    for number in range(3):
        document.title = f"current {number}"
        document.save(update_fields=["title"])
    sync_document_to_search(document.pk)
    sync_document_to_search(document.pk)
    upsert.assert_called_once()
    assert upsert.call_args.args[1].source_version == 4
    assert upsert.call_args.args[1].title == "current 2"


def test_broker_failure_after_commit_preserves_document_and_pending_state(
    django_capture_on_commit_callbacks,
    publisher,
):
    publisher.side_effect = OperationalError("broker unavailable")
    with django_capture_on_commit_callbacks(execute=True):
        document = DocumentFactory(content="successful OCR")
    assert Document.objects.get(pk=document.pk).content == "successful OCR"
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.last_synced_version == 0
    assert state.last_error == "OperationalError"
    assert state.source_version == 1


@pytest.mark.parametrize("deleted", ["soft", "hard", "absent"])
def test_deleted_or_absent_documents_never_upsert(deleted, upsert):
    document = DocumentFactory()
    document_id = document.pk
    if deleted == "soft":
        document.delete()
    else:
        Document.global_objects.filter(pk=document_id).hard_delete()
    sync_document_to_search(document_id)
    upsert.assert_not_called()
    assert SearchSyncState.objects.filter(pk=document_id).exists()


def test_unknown_operation_is_not_upserted(upsert):
    document = DocumentFactory()
    SearchSyncState.objects.filter(pk=document.pk).update(desired_operation="UNKNOWN")
    sync_document_to_search(document.pk)
    upsert.assert_not_called()


@pytest.mark.django_db(transaction=True)
def test_committed_document_to_mock_http_receipt(httpx_mock, http_transport, publisher):
    publisher.side_effect = lambda args, **kwargs: sync_document_to_search.apply(
        args=args,
        throw=True,
    )

    def receive(request):
        assert not connection.in_atomic_block
        payload = json.loads(request.content)
        assert payload["title"] == "final title"
        assert payload["content"] == "persisted OCR"
        assert payload["tag_ids"] == list(
            Document.objects.get(
                pk=int(request.url.path.rsplit("/", 1)[1]),
            ).tags.values_list("pk", flat=True),
        )
        return completed_http_response(request)

    httpx_mock.add_callback(receive)
    with search_sync_transaction():
        document = DocumentFactory(title="intermediate", content="persisted OCR")
        document.tags.add(TagFactory(name="final tag"))
        document.title = "final title"
        document.save()
        assert httpx_mock.get_requests() == []
    state = SearchSyncState.objects.get(pk=document.pk)
    assert state.source_version == state.last_synced_version == 1
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.django_db(transaction=True)
def test_http_outage_after_commit_preserves_upload(
    httpx_mock,
    http_transport,
    publisher,
):
    publisher.side_effect = lambda args, **kwargs: sync_document_to_search.apply(
        args=args,
    )
    httpx_mock.add_response(status_code=503, is_reusable=True)
    document = DocumentFactory(content="stored")
    assert Document.objects.get(pk=document.pk).content == "stored"
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 0


def test_external_sync_preserves_tantivy(backend, matched_ids, upsert):
    document = DocumentFactory(title="searchabletitle", content="content")
    backend.add_or_update(document)
    sync_document_to_search(document.pk)
    assert document.pk in matched_ids("searchabletitle")
    assert SearchSyncState.objects.get(pk=document.pk).last_synced_version == 1


@pytest.mark.django_db(transaction=True)
def test_sync_state_migration_can_be_reversed_and_reapplied():
    executor = MigrationExecutor(connection)
    executor.migrate([("documents", "0027_documentbarcode")])
    assert SearchSyncState._meta.db_table not in connection.introspection.table_names()
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert SearchSyncState._meta.db_table in connection.introspection.table_names()
