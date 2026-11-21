"""Version-fenced administrative release from the SEARCH dead letter state."""

from django.core.management.base import BaseCommand
from django.core.management.base import CommandError
from django.db import transaction

from documents.models import SearchSyncState
from documents.search.remote.sync import delivery_reset
from documents.search.remote.sync import publish_document_search_sync


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("document_id", type=int)
        parser.add_argument("--expected-version", type=int, required=True)

    def handle(self, *args, **options):
        with transaction.atomic():
            state = (
                SearchSyncState.objects.select_for_update()
                .filter(
                    document_id=options["document_id"],
                    source_version=options["expected_version"],
                )
                .first()
            )
            if state is None or not state.blocked_reason:
                raise CommandError("No quarantined revision matches this request.")
            reset = delivery_reset()
            reset.pop("attempt_count")
            SearchSyncState.objects.filter(pk=state.pk).update(**reset)
            transaction.on_commit(
                lambda: publish_document_search_sync(
                    state.pk,
                    state.source_version,
                    replay=True,
                ),
            )
        self.stdout.write("Quarantined revision released for bounded delivery.")
