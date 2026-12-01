"""Worker-side snapshots and bounded delivery through the SEARCH 1.0 client."""

import logging
import uuid
from datetime import timedelta

from celery import shared_task
from celery.app import autoretry
from django.conf import settings
from django.db import connection
from django.db import transaction
from django.db.models import F
from django.db.models import Q
from django.utils import timezone
from pydantic import ValidationError

from documents.models import Document
from documents.models import SearchSyncState
from documents.search.remote.client import SearchClient
from documents.search.remote.exceptions import SearchContractError
from documents.search.remote.exceptions import SearchResponseError
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.exceptions import SearchVersionConflictError
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_document
from documents.search.remote.schemas import IndexResult
from documents.search.remote.sync import delivery_reset
from documents.search.remote.sync import search_payload_hash

logger = logging.getLogger("paperless.search.remote")


@shared_task(
    name="documents.tasks.sync_document_to_search",
    bind=True,
    max_retries=5,
    queue="search_index_events",
    ignore_result=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def sync_document_to_search(self, document_id: int, *, replay: bool = False) -> None:
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return

    # Direct invocation is an explicit local retry, useful to administrative
    # callers. Broker deliveries always obey the durable gate, including replays.
    broker_delivery = not self.request.called_directly and not self.request.is_eager
    now = timezone.now()
    token = uuid.uuid4()
    # Take a coherent MVCC snapshot, then release every lock before HTTP.
    outer_snapshot = not connection.in_atomic_block
    with transaction.atomic():
        if outer_snapshot and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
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
        if broker_delivery and (
            state.blocked_reason
            or (state.next_retry_at is not None and state.next_retry_at > now)
            or (
                state.delivery_lease_until is not None
                and state.delivery_lease_until > now
            )
        ):
            return
        if state.blocked_reason:
            return
        if state.retry_count >= settings.SEARCH_SYNC_MAX_ATTEMPTS:
            # A worker can die on the final attempt before recording failure.
            # Expiry must lead to a terminal state, never endless republication.
            state.blocked_reason = "Quarantined"
            state.last_error = state.last_error or "DeliveryAttemptsExhausted"
            state.next_retry_at = state.delivery_token = state.delivery_lease_until = (
                None
            )
            state.save(
                update_fields=[
                    "blocked_reason",
                    "last_error",
                    "next_retry_at",
                    "delivery_token",
                    "delivery_lease_until",
                ],
            )
            return
        operation = state.desired_operation
        if operation not in SearchSyncState.Operation.values:
            state.blocked_reason = "InvalidOperation"
            state.save(update_fields=["blocked_reason"])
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
                state.blocked_reason = state.last_error
                state.attempt_count += 1
                state.last_attempt_at = timezone.now()
                state.save(
                    update_fields=[
                        "last_error",
                        "last_attempt_at",
                        "blocked_reason",
                        "attempt_count",
                    ],
                )
                return
            fingerprint = search_payload_hash(document_id, payload)
            if state.payload_hash != fingerprint:
                # Changes made while indexing was disabled can leave a pending
                # row older than the database. Give the snapshot its own revision.
                state.source_version += 1
                state.payload_hash = fingerprint
                for field, value in delivery_reset().items():
                    setattr(state, field, value)
                state.save(
                    update_fields=[
                        "source_version",
                        "payload_hash",
                        "updated_at",
                        *delivery_reset(),
                    ],
                )
                version = state.source_version
                payload = payload.model_copy(update={"source_version": version})
        state.last_attempt_at = timezone.now()
        state.attempt_count += 1
        state.retry_count += 1
        state.delivery_token = token
        # A killed worker cannot hold recovery hostage to Redis visibility_timeout.
        # Fence it at the DB as well as at SEARCH with source_version.
        state.delivery_lease_until = now + timedelta(
            seconds=settings.SEARCH_SYNC_DELIVERY_LEASE_SECONDS,
        )
        state.next_retry_at = None
        state.save(
            update_fields=[
                "last_attempt_at",
                "attempt_count",
                "retry_count",
                "blocked_reason",
                "delivery_token",
                "delivery_lease_until",
                "next_retry_at",
            ],
        )
        attempt = state.retry_count

    current = SearchSyncState.objects.filter(
        document_id=document_id,
        source_version=version,
        desired_operation=operation,
        delivery_token=token,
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
                result = client.delete_document(document_id, source_version=version)
            else:
                assert payload is not None
                result = client.upsert_document(document_id, payload)
        try:
            result = IndexResult.model_validate(result)
        except ValidationError:
            raise SearchResponseError(
                "Incompatible Search indexing confirmation.",
            ) from None
        if (
            result.document_id != document_id
            or result.source_version != version
            or result.status_code != (200 if payload is not None else 204)
            or (
                payload is not None
                and result.payload_checksum != search_payload_hash(document_id, payload)
            )
        ):
            raise SearchResponseError("Search receipt does not match snapshot.")
    except (SearchServiceError, ValidationError) as error:
        category = (
            SearchContractError.__name__
            if isinstance(error, ValidationError)
            else type(error).__name__
        )
        if isinstance(error, SearchVersionConflictError) and not current.exists():
            return
        delay = None
        if isinstance(error, SearchServiceError) and error.retryable:
            delay = autoretry.get_exponential_backoff_interval(
                factor=5,
                retries=attempt - 1,
                maximum=300,
                full_jitter=True,
            )
            delay = max(delay, error.retry_after or 0)
        exhausted = attempt >= settings.SEARCH_SYNC_MAX_ATTEMPTS
        updated = current.update(
            last_error=category,
            blocked_reason=("Quarantined" if exhausted else "")
            if delay is not None
            else category,
            next_retry_at=timezone.now() + timedelta(seconds=delay)
            if delay is not None and not exhausted
            else None,
            delivery_token=None,
            delivery_lease_until=None,
        )
        logger.warning(
            "Search sync failed document_id=%s version=%s category=%s",
            document_id,
            version,
            category,
        )
        if updated and exhausted:
            raise error
        if updated and delay is not None and not exhausted:
            # If retry publication fails the timestamp above still lets Beat
            # recover it. The next worker's budget comes from the DB, not headers.
            raise self.retry(
                exc=error,
                countdown=delay,
                max_retries=settings.SEARCH_SYNC_MAX_ATTEMPTS - 1,
            )
        return

    # A successful older request cannot complete a newer desired revision or
    # regress an acknowledgement recorded by a concurrent worker.
    current.filter(last_synced_version__lte=version).update(
        last_synced_version=version,
        last_synced_at=timezone.now(),
        last_synced_generation=result.index_generation or "",
        retry_count=0,
        last_error="",
        blocked_reason="",
        next_retry_at=None,
        delivery_token=None,
        delivery_lease_until=None,
    )


@shared_task(
    name="documents.tasks.recover_search_index",
    queue="search_index_events",
    ignore_result=True,
)
def recover_search_index() -> int:
    """Republish due intent even after broker loss, SIGKILL or a lost retry."""
    from documents.search.remote.sync import publish_document_search_sync

    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return 0
    now = timezone.now()
    states = (
        SearchSyncState.objects.filter(blocked_reason="")
        .filter(Q(last_synced_version__lt=F("source_version")) | ~Q(last_error=""))
        .filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now))
        .filter(Q(delivery_lease_until__isnull=True) | Q(delivery_lease_until__lte=now))
        .filter(
            Q(last_published_at__isnull=True)
            | Q(last_published_at__lte=now - timedelta(seconds=60))
            | Q(next_retry_at__lte=now),
        )
        .order_by(F("last_published_at").asc(nulls_first=True), "document_id")
        .values_list("document_id", "source_version", "last_synced_version")[
            : settings.SEARCH_SYNC_BATCH_SIZE
        ]
    )
    return sum(
        publish_document_search_sync(doc_id, version, replay=synced >= version)
        for doc_id, version, synced in states
    )


@shared_task(
    name="documents.tasks.audit_search_index",
    queue="search_index_events",
    ignore_result=True,
)
def audit_search_index(audit_id=None):
    """Drain bounded PIT pages within the producer's fixed cursor lifetime."""
    from documents.models import SearchIndexAudit
    from documents.search.remote.audit import run_remote_audit
    from documents.search.remote.reconciliation import SyncRunError

    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return {"status": "disabled"}
    try:
        with SearchClient() as client:
            generation = client.get_capabilities().index_generation
            audit = (
                SearchIndexAudit.objects.filter(generation=generation, dry_run=False)
                .exclude(phase__in=["completed", "diverged"])
                .order_by("-started_at")
                .first()
                if audit_id is None
                else None
            )
            proof = run_remote_audit(
                client,
                resume=audit_id or (audit.pk if audit else None),
                repair=True,
                batch_size=settings.SEARCH_SYNC_BATCH_SIZE,
                max_batches=1,
            )
        if proof.phase in {"inventory", "local"}:

            def publish():
                try:
                    audit_search_index.apply_async(
                        args=(str(proof.pk),),
                        retry=False,
                        expires=60,
                    )
                except Exception:
                    logger.warning(
                        "Search inventory continuation category=PublicationFailed",
                    )

            transaction.on_commit(publish, robust=True)
        return {"status": proof.phase}
    except (SearchServiceError, SyncRunError):
        return {"status": "unavailable"}


@shared_task(
    name="documents.tasks.reconcile_search_index",
    queue="search_index_events",
    ignore_result=True,
)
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
    from documents.models import SearchIndexAudit

    if (
        result.get("status") == "completed"
        or SearchIndexAudit.objects.exclude(phase__in=["completed", "diverged"])
        .filter(dry_run=False)
        .exists()
    ):
        result["remote_phase"] = audit_search_index()["status"]
    logger.info("Periodic search reconciliation result=%s", result)
    return result
