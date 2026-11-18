"""Worker-side snapshots and bounded delivery through the PAPERLESS-01 client."""

import logging

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError

from documents.models import Document
from documents.models import SearchSyncState
from documents.search.remote.client import SearchClient
from documents.search.remote.exceptions import SearchConnectionError
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.exceptions import SearchTimeoutError
from documents.search.remote.exceptions import SearchUnavailableError
from documents.search.remote.exceptions import SearchVersionConflictError
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_document
from documents.search.remote.sync import search_payload_hash

logger = logging.getLogger("paperless.search.remote")


@shared_task(
    name="documents.tasks.sync_document_to_search",
    autoretry_for=(SearchConnectionError, SearchTimeoutError, SearchUnavailableError),
    retry_kwargs={"max_retries": 5},
    retry_backoff=5,
    retry_backoff_max=300,
    retry_jitter=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def sync_document_to_search(document_id: int, *, replay: bool = False) -> None:
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return

    # Take a consistent snapshot, then release every lock before HTTP.
    with transaction.atomic():
        root = (
            Document.global_objects.select_for_update()
            .only("pk", "deleted_at")
            .filter(
                pk=document_id,
                root_document__isnull=True,
            )
            .first()
        )
        state = (
            SearchSyncState.objects.select_for_update()
            .filter(document_id=document_id)
            .first()
        )
        if state is None or (
            state.last_synced_version >= state.source_version and not replay
        ):
            return
        operation = state.desired_operation
        if operation not in SearchSyncState.Operation.values:
            return
        version = state.source_version
        payload = None
        if operation == SearchSyncState.Operation.UPSERT:
            if root is None or root.is_deleted:
                return
            document = get_search_document(document_id)
            if document is None:
                return
            try:
                payload = document_to_search_payload(document, version)
            except ValidationError:
                state.last_error = SearchContractError.__name__
                state.last_attempt_at = timezone.now()
                state.save(update_fields=["last_error", "last_attempt_at"])
                return
            fingerprint = search_payload_hash(payload)
            if state.payload_hash != fingerprint:
                # Changes made while indexing was disabled can leave a pending
                # row older than the database. Give the snapshot its own revision.
                state.source_version += 1
                state.payload_hash = fingerprint
                state.last_error = ""
                state.save(
                    update_fields=[
                        "source_version",
                        "payload_hash",
                        "last_error",
                        "updated_at",
                    ],
                )
                version = state.source_version
                payload = payload.model_copy(update={"version": version})
        state.last_attempt_at = timezone.now()
        state.save(update_fields=["last_attempt_at"])

    current = SearchSyncState.objects.filter(
        document_id=document_id,
        source_version=version,
        desired_operation=operation,
    )
    if not current.exists():
        return
    if operation == SearchSyncState.Operation.UPSERT and (
        not Document.objects.filter(
            pk=document_id,
            root_document__isnull=True,
        ).exists()
    ):
        return
    try:
        with SearchClient() as client:
            if operation == SearchSyncState.Operation.DELETE:
                result = client.delete_document(document_id, version=version)
            else:
                assert payload is not None
                result = client.upsert_document(payload)
        if result.document_id != document_id or result.version != version:
            raise SearchResponseError("Search receipt does not match snapshot.")
        if result.status != "completed":
            # A 202 only acknowledges acceptance. Replay the same idempotent
            # operation to confirm completion; otherwise retain the pending row.
            raise SearchUnavailableError("Search indexing is still pending.")
    except (SearchServiceError, ValidationError) as error:
        category = (
            SearchContractError.__name__
            if isinstance(error, ValidationError)
            else type(error).__name__
        )
        if isinstance(error, SearchVersionConflictError) and not current.exists():
            return
        current.update(last_error=category)
        logger.warning(
            "Search sync failed document_id=%s version=%s category=%s",
            document_id,
            version,
            category,
        )
        if isinstance(error, SearchServiceError) and error.retryable:
            raise
        return

    # A successful older request cannot complete a newer desired revision or
    # regress an acknowledgement recorded by a concurrent worker.
    current.filter(last_synced_version__lte=version).update(
        last_synced_version=version,
        last_synced_at=timezone.now(),
        last_error="",
    )


@shared_task(name="documents.tasks.reconcile_search_index", ignore_result=True)
def reconcile_search_index() -> dict[str, str | int | None]:
    """One bounded page per Beat tick; the next tick resumes the durable cursor."""
    from documents.search.remote.reconciliation import SyncBusyError
    from documents.search.remote.reconciliation import run_search_sync

    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return {"status": "disabled"}
    try:
        result = run_search_sync("reconcile", periodic=True, max_batches=1)
    except SyncBusyError:
        result = {"status": "busy"}
    logger.info("Periodic search reconciliation result=%s", result)
    return result
