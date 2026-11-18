"""Read-only validation before changing PAPERLESS_SEARCH_MODE on all workers."""

import json

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from documents.search.cutover import cutover_report


class Command(BaseCommand):
    help = "Validate SEARCH cutover/rollback prerequisites and emit a safe JSON report."

    def add_arguments(self, parser):
        parser.add_argument("target", choices=["legacy", "shadow", "external"])
        parser.add_argument(
            "--probe-user-id",
            type=int,
            help="Probe the query contract with an authenticated user's empty authorized scope.",
        )

    def handle(self, *args, **options):
        user = None
        if options["probe_user_id"] is not None:
            user = User.objects.filter(pk=options["probe_user_id"]).first()
            if user is None:
                raise CommandError("Probe user does not exist.")
        report = cutover_report(options["target"], probe_user=user)
        self.stdout.write(json.dumps(report, sort_keys=True))
        if not report["ready"]:
            raise CommandError(
                "Search mode transition is blocked. See the validation report.",
            )
