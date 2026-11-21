"""Administrative backfill/recovery of the external index, separate from Tantivy."""

import json
import uuid

from django.core.management import CommandError

from documents.management.commands.base import PaperlessCommand
from documents.search.remote.reconciliation import SyncRunError
from documents.search.remote.reconciliation import run_search_sync


class Command(PaperlessCommand):
    help = "Backfill or reconcile external SEARCH; reports scheduling, not remote completion."

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("operation", choices=["backfill", "reconcile"])
        parser.add_argument("--batch-size", type=int, default=None)
        parser.add_argument("--resume", type=uuid.UUID, default=None, metavar="RUN_ID")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--replay-deletes",
            action="store_true",
            help="Replay persisted tombstones, including acknowledged deletes (reconcile only).",
        )
        parser.add_argument(
            "--retry-permanent",
            action="store_true",
            help="Explicitly retry blocked contract/credential failures after correcting their cause.",
        )

    def handle(self, *args, **options):
        if options["replay_deletes"] and options["operation"] != "reconcile":
            raise CommandError("--replay-deletes requires reconcile.")
        if options["resume"] and (
            options["replay_deletes"] or options["retry_permanent"]
        ):
            raise CommandError(
                "Resume preserves the original policy; omit replay/retry flags.",
            )
        try:
            summary = run_search_sync(
                options["operation"],
                batch_size=options["batch_size"],
                resume=options["resume"],
                dry_run=options["dry_run"],
                replay_deletes=options["replay_deletes"],
                retry_permanent=options["retry_permanent"],
                progress=lambda value: self.stdout.write(json.dumps(value)),
            )
        except SyncRunError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(json.dumps(summary))
        if summary["status"] == "failed":
            raise CommandError(f"Scheduling failed; resume run {summary['run_id']}.")
