"""Complete logical projection, using root metadata and one effective version."""

from datetime import UTC
from datetime import datetime
from datetime import time

from django.db import connection
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import Note
from documents.search.remote.schemas import DocumentPayload
from documents.search.remote.wire import PublicSearchMetadata
from documents.search.remote.wire import SearchBarcode
from documents.search.remote.wire import SearchCustomField
from documents.search.remote.wire import SearchNote
from documents.versioning import versions_newest_first


def search_document_queryset():
    return (
        Document.objects.filter(root_document__isnull=True)
        .select_related("correspondent", "document_type", "storage_path")
        .prefetch_related(
            "tags",
            "barcodes",
            Prefetch(
                "notes",
                queryset=Note.objects.select_related("user").order_by("created", "pk"),
            ),
            Prefetch(
                "custom_fields",
                queryset=CustomFieldInstance.objects.select_related("field").order_by(
                    "created",
                    "pk",
                ),
            ),
            Prefetch(
                "versions",
                queryset=versions_newest_first(Document.objects.all()).prefetch_related(
                    "barcodes",
                )[:1],
                to_attr="_search_versions",
            ),
        )
    )


def get_search_document(document_id: int) -> Document | None:
    return search_document_queryset().filter(pk=document_id).first()


def get_search_documents(document_ids):
    """Hydrate a bounded batch in one MVCC snapshot, without retaining locks.

    Mapping the returned roots performs no further database reads. Callers must
    finish this function before invoking SEARCH or publishing repair messages.
    """
    outer_snapshot = not connection.in_atomic_block
    with transaction.atomic():
        if outer_snapshot and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return {
            document.pk: document
            for document in search_document_queryset().filter(pk__in=document_ids)
        }


def _utc(value):
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_default_timezone())
    return value.astimezone(UTC)


def _custom_field(instance):
    kinds = {
        CustomField.FieldDataType.INT: "integer",
        CustomField.FieldDataType.FLOAT: "number",
        CustomField.FieldDataType.BOOL: "boolean",
        CustomField.FieldDataType.DATE: "date",
    }
    kind = kinds.get(instance.field.data_type, "text")
    value = instance.value
    if kind == "date" and value is not None:
        value = value.isoformat()
    elif kind == "text":
        value = instance.value_for_search
    return SearchCustomField(
        name=instance.field.name,
        value=instance.value_for_search,
        field_id=instance.field_id,
        data_type=kind,
        typed_value=value,
    )


def document_to_search_payload(
    document: Document,
    source_version: int,
) -> DocumentPayload:
    if document.root_document_id is not None or not hasattr(
        document,
        "_search_versions",
    ):
        document = get_search_document(document.root_document_id or document.pk)
        if document is None:
            raise ValueError("Search root no longer exists.")
    effective = document._search_versions[0] if document._search_versions else document
    tags = sorted(document.tags.all(), key=lambda tag: tag.pk)
    return DocumentPayload(
        title=document.title,
        content=effective.content or "",
        created_at=datetime.combine(document.created, time.min, tzinfo=UTC),
        modified_at=_utc(document.modified),
        correspondent_id=document.correspondent_id,
        document_type_id=document.document_type_id,
        tag_ids=[tag.pk for tag in tags],
        owner_id=document.owner_id,
        source_version=source_version,
        public_metadata=PublicSearchMetadata(
            correspondent=document.correspondent.name
            if document.correspondent
            else None,
            document_type=document.document_type.name
            if document.document_type
            else None,
            storage_path=document.storage_path.name if document.storage_path else None,
            storage_path_id=document.storage_path_id,
            original_filename=document.original_filename,
            tag=[tag.name for tag in tags],
            checksum=document.checksum,
            asn=document.archive_serial_number,
            page_count=document.page_count,
            added=_utc(document.added),
            notes=[
                SearchNote(
                    note=note.note,
                    user=note.user.username if note.user else None,
                )
                for note in document.notes.all()
            ],
            custom_fields=[
                _custom_field(instance) for instance in document.custom_fields.all()
            ],
            barcodes=[
                SearchBarcode(value=barcode.value, format=barcode.format)
                for barcode in effective.barcodes.all()
            ],
        ),
    )
