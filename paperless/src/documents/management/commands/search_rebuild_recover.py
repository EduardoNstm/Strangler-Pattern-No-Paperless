"""Inspect or recover an exact fenced SEARCH administrative operation."""

import json

from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from documents.search.remote.client import SearchClient


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--operation-id")
        parser.add_argument("--expected-active-generation")
        parser.add_argument("--administrator-fenced", action="store_true")

    def handle(self, *args, **options):
        with SearchClient() as client:
            if options["operation_id"]:
                if (
                    not options["expected_active_generation"]
                    or not options["administrator_fenced"]
                ):
                    raise CommandError(
                        "Recovery requires the exact active generation and --administrator-fenced after stopping the failed administrator.",
                    )
                result = client.recover_rebuild(
                    operation_id=options["operation_id"],
                    active_generation=options["expected_active_generation"],
                )
            else:
                result = client.rebuild_status()
            self.stdout.write(json.dumps(result.model_dump(mode="json")))
