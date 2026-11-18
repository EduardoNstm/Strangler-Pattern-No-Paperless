from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [("documents", "0027_documentbarcode")]

    operations = [
        migrations.CreateModel(
            name="SearchSyncState",
            fields=[
                (
                    "document_id",
                    models.PositiveIntegerField(primary_key=True, serialize=False),
                ),
                ("source_version", models.PositiveBigIntegerField(default=1)),
                (
                    "desired_operation",
                    models.CharField(
                        choices=[("UPSERT", "Upsert")],
                        default="UPSERT",
                        max_length=16,
                    ),
                ),
                ("payload_hash", models.CharField(max_length=64)),
                ("last_synced_version", models.PositiveBigIntegerField(default=0)),
                ("last_synced_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("last_attempt_at", models.DateTimeField(blank=True, null=True)),
                (
                    "last_error",
                    models.CharField(blank=True, default="", max_length=100),
                ),
            ],
        ),
    ]
