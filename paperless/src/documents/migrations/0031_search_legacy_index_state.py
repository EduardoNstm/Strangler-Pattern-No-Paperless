from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [("documents", "0030_search_sync_run")]

    operations = [
        migrations.CreateModel(
            name="SearchLegacyIndexState",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("stale", models.BooleanField(default=False)),
                ("generation", models.PositiveBigIntegerField(default=0)),
            ],
        ),
    ]
