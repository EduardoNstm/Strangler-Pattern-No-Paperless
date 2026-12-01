from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [("documents", "0035_alter_searchauditentry_document_id_and_more")]
    operations = [
        migrations.AddField(
            model_name="searchruntimestate",
            name="activated_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="searchruntimestate",
            name="activated_generation",
            field=models.CharField(max_length=128, blank=True, default=""),
        ),
    ]
