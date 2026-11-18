"""Persistent rollback safety for the existing local indexing pipeline."""

from django.conf import settings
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
