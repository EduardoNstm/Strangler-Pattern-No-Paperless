"""Bounded resumable remote inventory verification and repair."""

import json

from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from documents.search.remote.audit import run_remote_audit
from documents.search.remote.client import SearchClient
from documents.search.remote.exceptions import SearchServiceError
from documents.search.remote.reconciliation import SyncRunError


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--resume")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--repair", action="store_true")
        parser.add_argument("--batch-size", type=int, default=100)
        parser.add_argument("--max-batches", type=int, default=1)

    def handle(self, *args, **options):
        try:
            with SearchClient() as client:
                audit = run_remote_audit(
                    client,
                    resume=options["resume"],
                    dry_run=options["dry_run"],
                    repair=options["repair"],
                    batch_size=options["batch_size"],
                    max_batches=options["max_batches"],
                )
        except (SyncRunError, SearchServiceError) as error:
            raise CommandError(type(error).__name__) from None
        self.stdout.write(
            json.dumps(
                {
                    "run_id": str(audit.pk),
                    "phase": audit.phase,
                    "generation": audit.generation,
                    "discrepancies": audit.discrepancies,
                    "repairs": audit.repairs,
                    "verified": audit.verified_at is not None,
                },
            ),
        )
