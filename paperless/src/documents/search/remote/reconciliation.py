"""Local desired-state discovery; remote integrity is proved by audit.py."""

from __future__ import annotations

import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.db.models import Q
from django.utils import timezone
from pydantic import ValidationError

from documents.models import Document
from documents.models import SearchSyncLease
from documents.models import SearchSyncRun
from documents.models import SearchSyncState
from documents.search.remote import exceptions
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_document
from documents.search.remote.sync import delivery_reset
from documents.search.remote.sync import publish_document_search_sync
from documents.search.remote.sync import schedule_document_search_deletion
from documents.search.remote.sync import schedule_document_search_sync
from documents.search.remote.sync import search_payload_hash

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterator

logger = logging.getLogger("paperless.search.remote")
LEASE_NAME = "external-search-discovery"
LEASE_DURATION = timedelta(minutes=5)
REMOTE_LIMITATION = "This local discovery run publishes durable intent only; remote integrity is not verified by this scan. Use search_index_audit to observe receipts and inventory."

PERMANENT_ERRORS = frozenset(
    name
    for name in dir(exceptions)
    if isinstance(error := getattr(exceptions, name), type)
    and issubclass(error, exceptions.SearchServiceError)
    and not error.retryable
)
SyncSummary = dict[str, str | int | None]


class SyncRunError(Exception):
    """Sanitized administrative failure."""


class SyncBusyError(SyncRunError):
    pass


def validate_batch_size(batch_size: int | None) -> int:
    size = settings.SEARCH_SYNC_BATCH_SIZE if batch_size is None else batch_size
    maximum = settings.SEARCH_SYNC_MAX_BATCH_SIZE
    if (
        isinstance(size, bool)
        or not isinstance(size, int)
        or maximum < 1
        or not 1 <= size <= maximum
    ):
        raise SyncRunError(f"batch_size must be between 1 and {maximum}.")
    return size


@contextmanager
def discovery_lease() -> Iterator[uuid.UUID]:
    """CAS ownership works on SQLite too; SELECT FOR UPDATE alone would not.

    Expiry permits recovery after SIGKILL. Every mutation/checkpoint first writes
    this row in its short transaction, fencing a process that lost ownership.
    """
    SearchSyncLease.objects.get_or_create(name=LEASE_NAME)
    owner = uuid.uuid4()
    now = timezone.now()
    acquired = (
        SearchSyncLease.objects.filter(name=LEASE_NAME)
        .filter(Q(owner__isnull=True) | Q(expires_at__lte=now))
        .update(owner=owner, expires_at=now + LEASE_DURATION)
    )
    if not acquired:
        raise SyncBusyError(
            "Another external search discovery owns the database lease.",
        )
    try:
        yield owner
    finally:
        SearchSyncLease.objects.filter(name=LEASE_NAME, owner=owner).update(
            owner=None,
            expires_at=None,
        )


def renew_lease(owner: uuid.UUID) -> None:
    now = timezone.now()
    if not SearchSyncLease.objects.filter(
        name=LEASE_NAME,
        owner=owner,
        expires_at__gt=now,
    ).update(expires_at=now + LEASE_DURATION):
        raise SyncBusyError(
            "Search discovery lease expired or changed owner; resume the run.",
        )


def next_ids(run: SearchSyncRun, batch_size: int) -> list[int]:
    if run.operation == SearchSyncRun.Operation.BACKFILL:
        return list(
            Document.objects.filter(
                root_document__isnull=True,
                pk__gt=run.cursor,
                pk__lte=run.upper_bound,
            )
            .order_by("pk")
            .values_list("pk", flat=True)[:batch_size],
        )
    # Include soft-deleted roots and hard-deleted tombstones without loading
    # their inventory into memory. UNION deduplicates roots with sync state.
    # Filter each side before UNION: filtering a combined queryset is unsupported.
    documents = (
        Document.global_objects.filter(
            root_document__isnull=True,
            pk__gt=run.cursor,
            pk__lte=run.upper_bound,
        )
        .order_by()
        .values_list("pk", flat=True)
    )
    states = (
        SearchSyncState.objects.filter(
            document_id__gt=run.cursor,
            document_id__lte=run.upper_bound,
        )
        .order_by()
        .values_list("document_id", flat=True)
    )
    return list(documents.union(states).order_by("pk")[:batch_size])


@dataclass(frozen=True)
class PlannedItem:
    operation: str | None = None
    version: int = 0
    replay: bool = False
    blocked: bool = False
    inconsistent: bool = False


def prepare_item(
    document_id: int,
    run: SearchSyncRun,
    *,
    owner: uuid.UUID | None,
) -> PlannedItem:
    """Prepare one current intent. No broker or HTTP call inside this transaction."""
    dry_run = owner is None
    with transaction.atomic():
        if owner is not None:
            renew_lease(owner)
        roots = Document.global_objects.only("pk", "root_document_id", "deleted_at")
        states = SearchSyncState.objects.all()
        if not dry_run:
            roots = roots.select_for_update()
            states = states.select_for_update()
        root = roots.filter(pk=document_id).first()
        state = states.filter(document_id=document_id).first()
        if root is not None and root.root_document_id is not None:
            if (
                state is not None
                and state.desired_operation == SearchSyncState.Operation.DELETE
            ):
                # A formerly independent document merged into a version keeps
                # a tombstone for its old logical ID.
                root = None
            else:
                # An internal version is never a logical unit, even with corrupt state.
                return PlannedItem(blocked=True, inconsistent=True)
        active = root is not None and not root.is_deleted
        if run.operation == SearchSyncRun.Operation.BACKFILL and not active:
            return PlannedItem()
        if root is None and state is None:
            return PlannedItem()

        operation = (
            SearchSyncState.Operation.UPSERT
            if active
            else SearchSyncState.Operation.DELETE
        )
        inconsistent = state is not None and (
            state.desired_operation != operation
            or state.source_version < 1
            or state.last_synced_version > state.source_version
        )
        invalid_counter = state is not None and (
            state.source_version < 1 or state.last_synced_version > state.source_version
        )
        if invalid_counter and state is not None and not dry_run:
            state.source_version = max(1, state.last_synced_version + 1)
            state.last_error = ""
            state.save(update_fields=["source_version", "last_error", "updated_at"])

        previous_version = state.source_version if state else 0
        previous_operation = state.desired_operation if state else None
        previous_hash = state.payload_hash if state else None
        try:
            if dry_run:
                fingerprint = ""
                if active:
                    document = get_search_document(document_id)
                    if document is None:
                        return PlannedItem()
                    fingerprint = search_payload_hash(
                        document_id,
                        document_to_search_payload(document, 1),
                    )
                changed = (
                    state is None
                    or previous_operation != operation
                    or (active and previous_hash != fingerprint)
                )
            else:
                if active:
                    schedule_document_search_sync(document_id, publish=False)
                else:
                    schedule_document_search_deletion(document_id, publish=False)
                state = SearchSyncState.objects.get(document_id=document_id)
                changed = state.source_version != previous_version
        except ValidationError:
            if not dry_run:
                state, _ = SearchSyncState.objects.get_or_create(
                    document_id=document_id,
                    defaults={"payload_hash": ""},
                )
                state.last_error = exceptions.SearchContractError.__name__
                state.blocked_reason = state.last_error
                state.save(update_fields=["last_error", "blocked_reason"])
            return PlannedItem(blocked=True, inconsistent=inconsistent)

        if (
            state is not None
            and (state.last_error in PERMANENT_ERRORS or state.blocked_reason)
            and not changed
            and not invalid_counter
            and not run.retry_permanent
        ):
            return PlannedItem(blocked=True, inconsistent=inconsistent)
        reprocess = False
        if state is not None and not changed and not invalid_counter:
            if run.retry_permanent and (
                state.blocked_reason or state.last_error in PERMANENT_ERRORS
            ):
                reprocess = True
                if not dry_run:
                    reset = delivery_reset()
                    reset.pop("attempt_count")
                    SearchSyncState.objects.filter(pk=state.pk).update(**reset)
                for field, value in delivery_reset().items():
                    if field != "attempt_count":
                        setattr(state, field, value)
            elif (state.next_retry_at and state.next_retry_at > timezone.now()) or (
                state.delivery_lease_until
                and state.delivery_lease_until > timezone.now()
            ):
                return PlannedItem(inconsistent=inconsistent)
        replay = run.operation == SearchSyncRun.Operation.BACKFILL or (
            operation == SearchSyncState.Operation.DELETE and run.replay_deletes
        )
        pending = (
            state is None
            or changed
            or invalid_counter
            or reprocess
            or state.last_synced_version < state.source_version
            or bool(state.last_error)
        )
        if not replay and not pending:
            return PlannedItem(inconsistent=inconsistent)
        return PlannedItem(
            operation=operation,
            version=state.source_version if state else 1,
            # A failed replay may already have an acknowledgement for this revision.
            replay=replay
            or (
                state is not None and state.last_synced_version >= state.source_version
            ),
            inconsistent=inconsistent,
        )


def run_summary(run: SearchSyncRun, *, dry_run: bool = False) -> SyncSummary:
    return {
        "run_id": str(run.pk) if not dry_run else None,
        "operation": run.operation,
        "status": "dry-run" if dry_run else run.status,
        "cursor": run.cursor,
        "upper_bound": run.upper_bound,
        "examined": run.examined,
        "enqueued": 0 if dry_run else run.enqueued,
        "candidates": run.enqueued if dry_run else None,
        "deletes_enqueued": 0 if dry_run else run.deletes_enqueued,
        "delete_candidates": run.deletes_enqueued if dry_run else None,
        "skipped": run.skipped,
        "blocked": run.blocked,
        "inconsistencies": run.inconsistencies,
        "scheduling_failures": run.scheduling_failures,
        "last_error": run.last_error,
        "started_at": run.started_at.isoformat(),
        "updated_at": run.updated_at.isoformat() if run.updated_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "remote_completion": "not awaited",
        "remote_inspection": REMOTE_LIMITATION,
    }


def _new_or_resume(
    operation: str,
    *,
    resume: uuid.UUID | None,
    periodic: bool,
    replay_deletes: bool,
    retry_permanent: bool,
) -> SearchSyncRun:
    if periodic:
        existing = (
            SearchSyncRun.objects.filter(
                periodic=True,
                operation=operation,
            )
            .exclude(status=SearchSyncRun.Status.COMPLETED)
            .order_by("started_at")
            .first()
        )
        resume = existing.pk if existing else None
    if resume is not None:
        try:
            run = SearchSyncRun.objects.get(pk=resume)
        except SearchSyncRun.DoesNotExist:
            raise SyncRunError("Search sync run does not exist.") from None
        if run.operation != operation or run.periodic != periodic:
            raise SyncRunError(
                "Run operation/origin does not match the requested operation.",
            )
        if run.status == SearchSyncRun.Status.COMPLETED:
            raise SyncRunError(
                "This scan is already completed; start a new run to replay it.",
            )
        # Resume preserves the original range and policy as well as the counters.
        return run
    document_max = (
        Document.global_objects.filter(root_document__isnull=True).aggregate(
            value=Max("pk"),
        )["value"]
        or 0
    )
    state_max = (
        SearchSyncState.objects.aggregate(value=Max("document_id"))["value"] or 0
        if operation == SearchSyncRun.Operation.RECONCILE
        else 0
    )
    return SearchSyncRun(
        operation=operation,
        periodic=periodic,
        replay_deletes=replay_deletes,
        retry_permanent=retry_permanent,
        upper_bound=max(document_max, state_max),
    )


def run_search_sync(
    operation: str,
    *,
    batch_size: int | None = None,
    resume: uuid.UUID | None = None,
    dry_run: bool = False,
    replay_deletes: bool = False,
    retry_permanent: bool = False,
    periodic: bool = False,
    max_batches: int | None = None,
    progress: Callable[[SyncSummary], None] | None = None,
) -> SyncSummary:
    if operation not in SearchSyncRun.Operation.values:
        raise SyncRunError("Unknown search sync operation.")
    size = validate_batch_size(batch_size)
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED and not dry_run:
        raise SyncRunError("External search indexing is disabled.")
    if dry_run:
        run = _new_or_resume(
            operation,
            resume=resume,
            periodic=periodic,
            replay_deletes=replay_deletes,
            retry_permanent=retry_permanent,
        )
        # Inspection counters describe only this preview, without touching a job.
        for field in (
            "examined",
            "enqueued",
            "deletes_enqueued",
            "skipped",
            "blocked",
            "inconsistencies",
            "scheduling_failures",
        ):
            setattr(run, field, 0)
        return _process(
            run,
            size,
            owner=None,
            progress=progress,
            max_batches=max_batches,
        )
    with discovery_lease() as owner:
        with transaction.atomic():
            renew_lease(owner)
            run = _new_or_resume(
                operation,
                resume=resume,
                periodic=periodic,
                replay_deletes=replay_deletes,
                retry_permanent=retry_permanent,
            )
            run.status = SearchSyncRun.Status.RUNNING
            run.finished_at = None
            run.last_error = ""
            run.save()
        return _process(
            run,
            size,
            owner=owner,
            progress=progress,
            max_batches=max_batches,
        )


def _process(
    run: SearchSyncRun,
    batch_size: int,
    *,
    owner: uuid.UUID | None,
    progress: Callable[[SyncSummary], None] | None,
    max_batches: int | None,
) -> SyncSummary:
    dry_run = owner is None

    def checkpoint() -> None:
        if owner is not None:
            with transaction.atomic():
                renew_lease(owner)
                run.save()

    try:
        batches = 0
        while max_batches is None or batches < max_batches:
            ids = next_ids(run, batch_size)
            if not ids:
                break
            for document_id in ids:
                logger.debug(
                    "Search document discovered run_id=%s document_id=%s",
                    run.pk,
                    document_id,
                )
                if not dry_run and not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
                    raise SyncRunError(
                        "External search indexing was disabled; resume the run.",
                    )
                item = prepare_item(document_id, run, owner=owner)
                if item.inconsistent:
                    logger.warning(
                        "Search local inconsistency run_id=%s document_id=%s blocked=%s",
                        run.pk,
                        document_id,
                        item.blocked,
                    )
                if (
                    item.operation
                    and not dry_run
                    and not publish_document_search_sync(
                        document_id,
                        item.version,
                        replay=item.replay,
                    )
                ):
                    run.scheduling_failures += 1
                    run.last_error = "PublicationFailed"
                    run.status = SearchSyncRun.Status.FAILED
                    # Intent is committed, but the failed ID remains after the cursor.
                    checkpoint()
                    return run_summary(run)
                run.examined += 1
                run.enqueued += int(item.operation is not None)
                run.deletes_enqueued += int(
                    item.operation == SearchSyncState.Operation.DELETE,
                )
                run.skipped += int(item.operation is None)
                run.blocked += int(item.blocked)
                run.inconsistencies += int(item.inconsistent)
                run.cursor = document_id
                checkpoint()
            batches += 1
            summary = run_summary(run, dry_run=dry_run)
            logger.info("Search discovery progress=%s", summary)
            if progress:
                progress(summary)
        if not next_ids(run, 1):
            run.status = SearchSyncRun.Status.COMPLETED
            run.finished_at = timezone.now()
        checkpoint()
        return run_summary(run, dry_run=dry_run)
    except BaseException as error:
        run.status = (
            SearchSyncRun.Status.INTERRUPTED
            if isinstance(error, (KeyboardInterrupt, SystemExit))
            else SearchSyncRun.Status.FAILED
        )
        run.last_error = type(error).__name__[:100]
        # If ownership was lost, leave the previous checkpoint untouched.
        try:
            checkpoint()
        except SyncBusyError:
            pass
        logger.warning(
            "Search discovery stopped run_id=%s category=%s",
            run.pk,
            run.last_error,
        )
        raise
