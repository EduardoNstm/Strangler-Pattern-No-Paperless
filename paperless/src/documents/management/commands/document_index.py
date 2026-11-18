import logging

import filelock
from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction

from documents.management.commands.base import PaperlessCommand
from documents.models import Document
from documents.models import SearchLegacyIndexState
from documents.search import get_backend
from documents.search import needs_rebuild
from documents.search import reset_backend
from documents.search import wipe_index
from documents.search.legacy import mark_legacy_stale

logger = logging.getLogger("paperless.management.document_index")


class Command(PaperlessCommand):
    """
    Django management command for search index operations.

    Provides subcommands for reindexing documents and optimizing the search index.
    Supports conditional reindexing based on schema version and language changes.
    """

    help = "Manages the document index."

    supports_progress_bar = True
    supports_multiprocessing = False

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("command", choices=["reindex", "optimize"])
        parser.add_argument(
            "--recreate",
            action="store_true",
            default=False,
            help="Wipe and recreate the index from scratch (only used with reindex).",
        )
        parser.add_argument(
            "--if-needed",
            action="store_true",
            default=False,
            help=(
                "Skip reindex if the index is already up to date. "
                "Checks schema version and search language sentinels. "
                "Safe to run on every startup or upgrade."
            ),
        )
        parser.add_argument(
            "--heap-size-mb",
            type=int,
            default=None,
            help=(
                "Tantivy writer memory budget in MB for a full reindex "
                "(split across writer threads). Defaults to 512MB; lower "
                "this on memory-constrained hosts. Larger values buffer "
                "more documents before flushing a segment, deferring "
                "merge work rather than avoiding it."
            ),
        )

    def handle(self, *args, **options):
        if options["command"] == "reindex":
            lock = filelock.FileLock(
                str(settings.INDEX_DIR.parent / ".legacy-reindex.lock"),
            )
            with lock.acquire(timeout=30):
                return self._handle_index(*args, **options)
        return self._handle_index(*args, **options)

    def _handle_index(self, *args, **options):
        generation = None
        if options["command"] == "reindex":
            if not settings.SEARCH_LEGACY_INDEX_WRITES_ENABLED:
                raise CommandError("Enable legacy index writes before reindexing.")
            # Persist before the rebuild transaction so failure retains the block.
            # An --if-needed no-op cannot certify a data-level stale index.
            if options.get("if_needed") and not needs_rebuild(settings.INDEX_DIR):
                if SearchLegacyIndexState.objects.filter(pk=1, stale=True).exists():
                    self.stdout.write(
                        "Legacy data freshness remains blocked. Run a full reindex.",
                    )
                else:
                    self.stdout.write("Search index is up to date.")
                return
            mark_legacy_stale()
            generation = SearchLegacyIndexState.objects.get(pk=1).generation
        with transaction.atomic():
            if options["command"] == "reindex":
                if options.get("recreate"):
                    wipe_index(settings.INDEX_DIR)

                documents = Document.objects.select_related(
                    "correspondent",
                    "document_type",
                    "storage_path",
                    "owner",
                ).prefetch_related(
                    "tags",
                    "notes__user",
                    "custom_fields__field",
                    "versions",
                    "barcodes",
                    "versions__barcodes",
                )
                total = documents.count()
                rebuild_kwargs = {}
                if options.get("heap_size_mb") is not None:
                    rebuild_kwargs["writer_heap_bytes"] = (
                        options["heap_size_mb"] * 1_000_000
                    )
                get_backend().rebuild(
                    documents,
                    iter_wrapper=lambda pairs: self.track(
                        pairs,
                        description="Indexing documents...",
                        total=total,
                    ),
                    **rebuild_kwargs,
                )
                reset_backend()

            elif options["command"] == "optimize":
                logger.info(
                    "document_index optimize is a no-op — Tantivy manages "
                    "segment merging automatically.",
                )
        if generation is not None and not SearchLegacyIndexState.objects.filter(
            pk=1,
            generation=generation,
        ).update(stale=False):
            raise CommandError(
                "Concurrent legacy writes detected. Repeat reindex with document writers quiesced.",
            )
