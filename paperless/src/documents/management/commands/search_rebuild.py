"""Non-destructive candidate backfill, manifest verification and CAS activation."""

import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from django.utils import timezone

from documents.models import SearchIndexAudit
from documents.models import SearchRebuildRun
from documents.models import SearchRuntimeState
from documents.models import SearchSyncState
from documents.search.remote.audit import pending
from documents.search.remote.audit import watermark
from documents.search.remote.checksum import search_payload_hash
from documents.search.remote.client import SearchClient
from documents.search.remote.mapper import document_to_search_payload
from documents.search.remote.mapper import get_search_documents


def local_manifest():
    digest = hashlib.sha256()
    digest.update(b"[")
    separator = b""
    for state in SearchSyncState.objects.order_by("document_id").iterator(
        chunk_size=100,
    ):
        row = [
            state.document_id,
            state.source_version,
            state.desired_operation == "DELETE",
            state.payload_hash if state.desired_operation == "UPSERT" else None,
        ]
        digest.update(separator + json.dumps(row, separators=(",", ":")).encode())
        separator = b","
    digest.update(b"]")
    return digest.hexdigest()


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--resume")
        parser.add_argument("--batch-size", type=int, default=100)
        parser.add_argument("--activate", action="store_true")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--replay",
            action="store_true",
            help="With --resume, replay source revisions from the beginning without deleting the candidate",
        )

    def handle(self, *args, **options):
        if not 1 <= options["batch_size"] <= 1000:
            raise CommandError("Batch size must be 1..1000.")
        if options["replay"] and not options["resume"]:
            raise CommandError("Replay requires --resume.")
        with SearchClient() as client:
            generation = client.get_capabilities().index_generation
            if options["dry_run"]:
                self.stdout.write(
                    json.dumps(
                        {
                            "active_generation": generation,
                            "pending": pending(),
                            "manifest": local_manifest(),
                        },
                    ),
                )
                return
            audit = (
                SearchIndexAudit.objects.filter(
                    generation=generation,
                    phase="completed",
                    dry_run=False,
                    error="",
                    verified_at__gte=timezone.now()
                    - timedelta(
                        seconds=settings.SEARCH_RECONCILIATION_MAX_AGE_SECONDS,
                    ),
                )
                .order_by("-verified_at")
                .first()
            )
            if (
                audit is None
                or pending()
                or SearchSyncState.objects.filter(
                    updated_at__gt=audit.verified_at,
                ).exists()
            ):
                raise CommandError(
                    "A verified active index and no pending delivery are required.",
                )
            if options["resume"]:
                run = SearchRebuildRun.objects.get(pk=options["resume"])
            else:
                prepared = client.prepare_rebuild(generation)
                run = SearchRebuildRun.objects.create(
                    generation=prepared.index_generation,
                    source_generation=generation,
                )
            if run.source_generation != generation:
                raise CommandError(
                    "Active generation changed; inspect the candidate before proceeding.",
                )
            if options["replay"]:
                if run.status == "active":
                    raise CommandError(
                        "An active generation cannot be backfilled as a candidate.",
                    )
                run.cursor, run.status, run.manifest_checksum = 0, "backfill", ""
                run.save(update_fields=["cursor", "status", "manifest_checksum"])
            states = list(
                SearchSyncState.objects.filter(document_id__gt=run.cursor).order_by(
                    "document_id",
                )[: options["batch_size"]],
            )
            documents = get_search_documents(state.document_id for state in states)
            for state in states:
                document = documents.get(state.document_id)
                payload = (
                    document_to_search_payload(document, state.source_version)
                    if document
                    else None
                )
                if (state.desired_operation == "UPSERT") != bool(document) or (
                    payload
                    and search_payload_hash(state.document_id, payload)
                    != state.payload_hash
                ):
                    raise CommandError(
                        "Local desired state is inconsistent; reconcile first.",
                    )
                client.backfill_rebuild(
                    run.generation,
                    state.document_id,
                    state.source_version,
                    payload,
                )
                run.cursor = state.document_id
                run.save(update_fields=["cursor"])
            if not SearchSyncState.objects.filter(document_id__gt=run.cursor).exists():
                before = watermark()
                proof = client.verify_rebuild(run.generation)
                manifest = local_manifest()
                if (
                    before != watermark()
                    or pending()
                    or proof.manifest_checksum != manifest
                    or proof.index_generation != run.generation
                    or proof.source_generation != generation
                    or proof.status != "verified"
                ):
                    raise CommandError(
                        "Candidate manifest differs from the database; reconcile and replay.",
                    )
                run.status, run.manifest_checksum = "verified", manifest
                run.save()
                if options["activate"]:
                    activated = client.activate_rebuild(
                        run.generation,
                        active_generation=generation,
                        manifest_checksum=manifest,
                    )
                    if (
                        activated.index_generation != run.generation
                        or activated.status != "active"
                        or activated.manifest_checksum != manifest
                    ):
                        raise CommandError(
                            "The candidate activation receipt is incompatible; inspect the active generation.",
                        )
                    run.status = "active"
                    run.save(update_fields=["status"])
                    from documents.search.routing import search_mode

                    runtime, _ = SearchRuntimeState.objects.get_or_create(
                        pk=1,
                        defaults={"mode": search_mode()},
                    )
                    (
                        runtime.generation,
                        runtime.consumers_verified_at,
                        runtime.consumers_generation,
                    ) = run.generation, None, ""
                    runtime.save(
                        update_fields=[
                            "generation",
                            "consumers_verified_at",
                            "consumers_generation",
                        ],
                    )
                    cache.delete("search-external-readiness")
            self.stdout.write(
                json.dumps(
                    {
                        "run_id": str(run.pk),
                        "generation": run.generation,
                        "cursor": run.cursor,
                        "status": run.status,
                    },
                ),
            )
