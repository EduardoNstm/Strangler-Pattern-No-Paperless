"""Validate evidence and optionally apply a persistent search transition."""

import json

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from documents.models import SearchRuntimeState
from documents.search.cutover import cutover_report


class Command(BaseCommand):
    help = "Validate SEARCH cutover/rollback prerequisites and emit a safe JSON report."

    def add_arguments(self, parser):
        parser.add_argument("target", choices=["legacy", "shadow", "external"])
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--generation")
        parser.add_argument(
            "--probe-user-id",
            type=int,
            help="Verify positive and negative queries using this user's authorized documents.",
        )

    def handle(self, *args, **options):
        user = None
        if options["probe_user_id"] is not None:
            user = User.objects.filter(pk=options["probe_user_id"]).first()
            if user is None:
                raise CommandError("Probe user does not exist.")
        if options["generation"]:
            from documents.search.remote.client import SearchClient

            with SearchClient() as client:
                if client.get_capabilities().index_generation != options["generation"]:
                    raise CommandError("The selected generation is not active.")
        report = cutover_report(
            options["target"],
            probe_user=user,
            expected_generation=options["generation"],
        )
        self.stdout.write(json.dumps(report, sort_keys=True))
        if not report["ready"]:
            raise CommandError(
                "Search mode transition is blocked. See the validation report.",
            )

        if options["apply"]:
            defaults = {"mode": options["target"]}
            if options["target"] == "external":
                from django.utils import timezone

                defaults.update(
                    generation=report["checks"]["generation"],
                    activated_generation=report["checks"]["generation"],
                    activated_at=timezone.now(),
                )
            else:
                defaults.update(activated_generation="", activated_at=None)
            if options["generation"]:
                defaults["generation"] = options["generation"]
            SearchRuntimeState.objects.update_or_create(
                pk=1,
                defaults=defaults,
            )
            cache.delete("search-external-readiness")
