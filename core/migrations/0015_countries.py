"""Keep old and concurrently created addresses unassigned during an upgrade."""

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError

import core.countries


def require_empty_countries(apps, schema_editor):
    schema_editor.execute("LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE")
    if apps.get_model("core", "lab").objects.exclude(country="").exists():
        raise IrreversibleError("A lab has a recorded country.")


class Migration(migrations.Migration):
    dependencies = [("core", "0014_dashboard_complaint_days")]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="country",
            field=models.CharField(
                blank=True,
                max_length=2,
                choices=core.countries.country_choices,
                db_default="",
                default="",
            ),
        ),
        migrations.AlterField(
            model_name="lab",
            name="state",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AlterField(
            model_name="lab",
            name="postal_code",
            field=models.CharField(blank=True, max_length=32, verbose_name="ZIP code"),
        ),
        migrations.RunPython(migrations.RunPython.noop, require_empty_countries),
    ]
