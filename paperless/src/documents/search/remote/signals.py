"""Relationship changes that do not pass through Document.save()."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings
from django.db.models.signals import m2m_changed
from django.db.models.signals import post_delete
from django.db.models.signals import post_save
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django_softdelete.signals import post_restore
from django_softdelete.signals import post_soft_delete

from documents.models import Correspondent
from documents.models import Document
from documents.models import DocumentType
from documents.models import Tag
from documents.search.remote.sync import schedule_document_search_deletion
from documents.search.remote.sync import schedule_document_search_sync

if TYPE_CHECKING:
    from collections.abc import Iterable


@receiver(post_soft_delete, sender=Document)
@receiver(post_delete, sender=Document)
def search_document_deleted(
    sender: object,
    instance: Document,
    **kwargs: object,
) -> None:
    if instance.root_document_id is None:
        schedule_document_search_deletion(instance.pk)
    else:
        # A version is never a separate search result. If the root is active,
        # re-evaluate its newest surviving OCR content; otherwise this is a no-op.
        schedule_document_search_sync(instance.root_document_id)


@receiver(post_restore, sender=Document)
def search_document_restored(
    sender: object,
    instance: Document,
    **kwargs: object,
) -> None:
    # Read current data after restoration (including cascaded versions), never
    # reuse the old task's payload or the revision before the DELETE.
    schedule_document_search_sync(instance.root_document_id or instance.pk)


@receiver(m2m_changed, sender=Document.tags.through)
def search_tags_changed(
    sender: object,
    instance: Document | Tag,
    *,
    action: str,
    reverse: bool,
    pk_set: set[int] | None,
    **kwargs: object,
) -> None:
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return
    if isinstance(instance, Tag) and action == "pre_clear":
        instance._search_cleared_document_ids = list(
            instance.documents.values_list("pk", flat=True),
        )
    if action not in {"post_add", "post_remove", "post_clear"}:
        return
    document_ids: Iterable[int]
    if isinstance(instance, Tag):
        document_ids = (
            getattr(instance, "_search_cleared_document_ids", [])
            if action == "post_clear"
            else (pk_set or set())
        )
    else:
        document_ids = [instance.pk]
    for document_id in document_ids:
        schedule_document_search_sync(document_id)


@receiver(pre_delete, sender=Tag)
@receiver(pre_delete, sender=Correspondent)
@receiver(pre_delete, sender=DocumentType)
def remember_search_documents(
    sender: object,
    instance: Tag | Correspondent | DocumentType,
    **kwargs: object,
) -> None:
    if settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        setattr(
            instance,
            "_search_document_ids",
            list(instance.documents.values_list("pk", flat=True)),
        )


@receiver(post_save, sender=Tag)
@receiver(post_save, sender=Correspondent)
@receiver(post_save, sender=DocumentType)
@receiver(post_delete, sender=Tag)
@receiver(post_delete, sender=Correspondent)
@receiver(post_delete, sender=DocumentType)
def search_metadata_changed(
    sender: object,
    instance: Tag | Correspondent | DocumentType,
    **kwargs: object,
) -> None:
    if not settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        return
    document_ids = (
        getattr(instance, "_search_document_ids", None)
        if kwargs.get("signal") is post_delete
        else None
    )
    if document_ids is None:
        document_ids = instance.documents.values_list("pk", flat=True)
    for document_id in document_ids:
        schedule_document_search_sync(document_id)
