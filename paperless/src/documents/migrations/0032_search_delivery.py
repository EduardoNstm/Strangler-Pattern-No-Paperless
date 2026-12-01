from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [("documents", "0031_search_legacy_index_state")]

    operations = [
        migrations.AddField(
            model_name="searchsyncstate",
            name=name,
            field=field,
        )
        for name, field in [
            ("attempt_count", models.PositiveIntegerField(default=0)),
            ("retry_count", models.PositiveIntegerField(default=0)),
            ("publish_attempt_count", models.PositiveIntegerField(default=0)),
            ("last_published_at", models.DateTimeField(null=True, blank=True)),
            (
                "next_retry_at",
                models.DateTimeField(null=True, blank=True, db_index=True),
            ),
            (
                "blocked_reason",
                models.CharField(max_length=100, blank=True, default=""),
            ),
            ("delivery_token", models.UUIDField(null=True, blank=True)),
            ("delivery_lease_until", models.DateTimeField(null=True, blank=True)),
        ]
    ]
