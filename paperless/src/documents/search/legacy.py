"""Persistent rollback safety for the existing local indexing pipeline."""

import logging

from django.conf import settings
from django.db import transaction
from django.db.models import F

from documents.models import SearchLegacyIndexState


def mark_legacy_stale() -> None:
    SearchLegacyIndexState.objects.get_or_create(pk=1)
    SearchLegacyIndexState.objects.filter(pk=1).update(
        generation=F("generation") + 1,
        stale=True,
    )


def legacy_writes_enabled() -> bool:
    if settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED:
        return True
    mark_legacy_stale()
    return False


def remove_from_index_after_commit(document_ids) -> None:
    ids = tuple(document_ids)

    def remove_committed_documents():
        from documents.search import get_backend

        if not ids or not legacy_writes_enabled():
            return
        try:
            backend = get_backend()
            for document_id in ids:
                # Retain the backend's existing bounded lock retry/deferred
                # removal, while never enqueueing work for a rolled-back delete.
                backend.remove(document_id)
        except Exception:
            mark_legacy_stale()
            logging.getLogger("paperless.search").warning(
                "Legacy removal failed category=IndexWriteError",
            )

    transaction.on_commit(remove_committed_documents, robust=True)
