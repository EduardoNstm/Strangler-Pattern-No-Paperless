from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [("documents", "0028_searchsyncstate")]

    operations = [
        migrations.AlterField(
            model_name="searchsyncstate",
            name="desired_operation",
            field=models.CharField(
                choices=[("UPSERT", "Upsert"), ("DELETE", "Delete")],
                default="UPSERT",
                max_length=16,
            ),
        ),
    ]
