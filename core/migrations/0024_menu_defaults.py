from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0023_laboratory_credentials")]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="menu_defaults",
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
        migrations.AddField(
            model_name="lab",
            name="menu_revision",
            field=models.PositiveIntegerField(db_default=1, default=1),
        ),
    ]
