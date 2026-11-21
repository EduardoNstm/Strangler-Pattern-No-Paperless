"""Transactional desired state, with publication deferred until commit."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from documents.models import Document
from documents.models import SearchSyncState
from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_document

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger("paperless.search.remote")
_pending: ContextVar[set[int] | None] = ContextVar("search_sync_pending", default=None)


def delivery_reset() -> dict[str, object]:
    """New intent/admin retry invalidates any previous worker's ownership."""
    return {
        "attempt_count": 0,
        "retry_count": 0,
        "next_retry_at": None,
        "blocked_reason": "",
        "delivery_token": None,
        "delivery_lease_until": None,
        "last_error": "",
    }


@contextmanager
def search_sync_transaction() -> Iterator[None]:
    """Coalesce a mutation's saves, relationships and events into its final state.

    Each nested scope owns its IDs so rolled-back savepoints discard their work.
    The flag-off path preserves callers' original transaction boundaries.
    """
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        yield
        return
    parent = _pending.get()
    pending: set[int] = set()
    token = _pending.set(pending)
    try:
        with transaction.atomic():
            yield
            _pending.reset(token)
            if parent is None:
                for document_id in sorted(pending):
                    schedule_document_search_sync(document_id)
            else:
                parent.update(pending)
    finally:
        # reset() is valid once per token, including exceptional exits.
        if _pending.get() is pending:
            _pending.reset(token)


def publish_document_search_sync(
    document_id: int,
    version: int,
    *,
    replay: bool = False,
) -> bool:
    from documents.tasks import sync_document_to_search

    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return False
    current = SearchSyncState.objects.filter(
        document_id=document_id,
        source_version=version,
    )
    if not current.update(publish_attempt_count=F("publish_attempt_count") + 1):
        return False
    try:
        options = {"kwargs": {"replay": True}} if replay else {}
        sync_document_to_search.apply_async(
            args=(document_id,),
            retry=False,
            **options,
        )
    except Exception as error:
        # The committed row is the recovery source even if the broker is down.
        SearchSyncState.objects.filter(
            document_id=document_id,
            source_version=version,
        ).update(last_error=type(error).__name__[:100])
        logger.warning(
            "Search publication failed document_id=%s version=%s category=%s",
            document_id,
            version,
            type(error).__name__,
        )
        return False
    current.update(last_published_at=timezone.now())
    return True


def schedule_document_search_sync(document_id: int, *, publish: bool = True) -> None:
    if not settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED:
        from documents.search.legacy import mark_legacy_stale

        mark_legacy_stale()
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return
    pending = _pending.get()
    if pending is not None:
        pending.add(document_id)
        return

    with transaction.atomic():
        root_id = (
            Document.objects.filter(pk=document_id)
            .values_list("root_document_id", flat=True)
            .first()
        ) or document_id
        if (
            root_id != document_id
            and SearchSyncState.objects.filter(
                document_id=document_id,
            ).exists()
        ):
            # An existing logical document can become an internal version.
            # Retain the old ID's tombstone to retire its independent result.
            schedule_document_search_deletion(document_id, publish=publish)
        # Serialize creation of the unique state row and payload snapshots with
        # the same root-row lock used by the worker, before reading metadata.
        root = (
            Document.objects.select_for_update()
            .only("pk")
            .filter(
                pk=root_id,
                root_document__isnull=True,
            )
            .first()
        )
        if root is None:
            return
        document = get_search_document(root_id)
        if document is None:
            return
        payload = document_to_search_payload(document, source_version=1)
        fingerprint = search_payload_hash(root_id, payload)
        state, created = SearchSyncState.objects.select_for_update().get_or_create(
            document_id=root_id,
            defaults={"payload_hash": fingerprint},
        )
        if not created:
            if (
                state.payload_hash == fingerprint
                and state.desired_operation == SearchSyncState.Operation.UPSERT
            ):
                return
            SearchSyncState.objects.filter(pk=state.pk).update(
                source_version=F("source_version") + 1,
                desired_operation=SearchSyncState.Operation.UPSERT,
                payload_hash=fingerprint,
                updated_at=timezone.now(),
                **delivery_reset(),
            )
            state.refresh_from_db()
        transaction.on_commit(lambda: cache.delete("search-external-readiness"))
        if publish:
            transaction.on_commit(
                partial(publish_document_search_sync, root_id, state.source_version),
            )


def schedule_document_search_deletion(
    document_id: int,
    *,
    publish: bool = True,
) -> None:
    """Persist a logical root's tombstone, even after its Document row is gone.

    Repeated soft/hard deletion hooks reuse the same revision. Only a later
    UPSERT (for example a restore) makes another DELETE revision necessary.
    """
    if not settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED:
        from documents.search.legacy import mark_legacy_stale

        mark_legacy_stale()
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return
    with transaction.atomic():
        # Keep the root -> state lock order shared with upserts and workers.
        # An absent root is normal on post_delete; the state has no FK to it.
        Document.global_objects.select_for_update().only("pk").filter(
            pk=document_id,
        ).first()
        state, created = SearchSyncState.objects.select_for_update().get_or_create(
            document_id=document_id,
            defaults={
                "desired_operation": SearchSyncState.Operation.DELETE,
                "payload_hash": "",
            },
        )
        if not created:
            if state.desired_operation == SearchSyncState.Operation.DELETE:
                return
            state.source_version += 1
            state.desired_operation = SearchSyncState.Operation.DELETE
            state.payload_hash = ""
            for field, value in delivery_reset().items():
                setattr(state, field, value)
            state.save(
                update_fields=[
                    "source_version",
                    "desired_operation",
                    "payload_hash",
                    "updated_at",
                    *delivery_reset(),
                ],
            )
        transaction.on_commit(lambda: cache.delete("search-external-readiness"))
        if publish:
            transaction.on_commit(
                partial(
                    publish_document_search_sync,
                    document_id,
                    state.source_version,
                ),
            )


def schedule_search_sync_for_event(
    sender: object,
    document: Document,
    **kwargs: object,
) -> None:
    schedule_document_search_sync(document.pk)
