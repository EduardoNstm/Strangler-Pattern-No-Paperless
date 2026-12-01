"""Relationship changes that do not pass through Document.save()."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import m2m_changed
from django.db.models.signals import post_delete
from django.db.models.signals import post_save
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django_softdelete.signals import post_restore
from django_softdelete.signals import post_soft_delete
from guardian.models import GroupObjectPermission
from guardian.models import UserObjectPermission

from documents.models import Correspondent
from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import DocumentBarcode
from documents.models import DocumentType
from documents.models import Note
from documents.models import StoragePath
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
@receiver(pre_delete, sender=StoragePath)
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
@receiver(post_save, sender=StoragePath)
@receiver(post_delete, sender=Tag)
@receiver(post_delete, sender=Correspondent)
@receiver(post_delete, sender=DocumentType)
@receiver(post_delete, sender=StoragePath)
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


@receiver(post_save, sender=Note)
@receiver(post_delete, sender=Note)
@receiver(post_soft_delete, sender=Note)
@receiver(post_restore, sender=Note)
@receiver(post_save, sender=CustomFieldInstance)
@receiver(post_delete, sender=CustomFieldInstance)
@receiver(post_soft_delete, sender=CustomFieldInstance)
@receiver(post_restore, sender=CustomFieldInstance)
@receiver(post_save, sender=DocumentBarcode)
@receiver(post_delete, sender=DocumentBarcode)
def searchable_child_changed(sender, instance, **kwargs):
    if instance.document_id:
        schedule_document_search_sync(instance.document_id)


@receiver(pre_delete, sender=CustomField)
def remember_custom_field_documents(sender, instance, **kwargs):
    instance._search_document_ids = list(
        instance.fields.values_list("document_id", flat=True).distinct(),
    )


@receiver(post_save, sender=CustomField)
@receiver(post_delete, sender=CustomField)
def custom_field_definition_changed(sender, instance, **kwargs):
    ids = getattr(instance, "_search_document_ids", None)
    if ids is None:
        ids = instance.fields.values_list("document_id", flat=True).distinct()
    for document_id in ids:
        schedule_document_search_sync(document_id)


@receiver(post_save, sender=User)
def note_author_changed(sender, instance, **kwargs):
    for document_id in (
        instance.notes.exclude(document=None)
        .values_list("document_id", flat=True)
        .distinct()
    ):
        schedule_document_search_sync(document_id)


@receiver(pre_delete, sender=User)
def remember_note_author_documents(sender, instance, **kwargs):
    if settings.SEARCH_EXTERNAL_INDEXING_ENABLED:
        instance._search_note_document_ids = list(
            instance.notes.values_list("document_id", flat=True).distinct(),
        )


@receiver(post_delete, sender=User)
def note_author_deleted(sender, instance, **kwargs):
    for document_id in getattr(instance, "_search_note_document_ids", ()):
        schedule_document_search_sync(document_id)


# ACL stays authoritative in Django and guardian; SEARCH receives only a fresh
# allowlist per request. Permission rows must never become indexed ACL copies.


@receiver(post_save, sender=GroupObjectPermission)
@receiver(post_delete, sender=GroupObjectPermission)
@receiver(post_save, sender=UserObjectPermission)
@receiver(post_delete, sender=UserObjectPermission)
@receiver(m2m_changed, sender=User.groups.through)
@receiver(m2m_changed, sender=User.user_permissions.through)
@receiver(m2m_changed, sender=Group.permissions.through)
def authorization_changed(sender, **kwargs):
    if not settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED:
        from documents.search.legacy import mark_legacy_stale

        mark_legacy_stale()
    transaction.on_commit(lambda: cache.delete("search-external-readiness"))
