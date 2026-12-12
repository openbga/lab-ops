"""Keep old and concurrently created addresses unassigned during an upgrade."""

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError

import core.countries


def require_empty_countries(apps, schema_editor):
    schema_editor.execute("LOCK TABLE clients_client, clients_clientsite IN ACCESS EXCLUSIVE MODE")
    if apps.get_model("clients", "client").objects.exclude(country="").exists():
        raise IrreversibleError("A client has a recorded country.")
    if apps.get_model("clients", "clientsite").objects.exclude(country="").exists():
        raise IrreversibleError("A client site has a recorded country.")


class Migration(migrations.Migration):
    dependencies = [("clients", "0008_grant_ends")]

    operations = [
        migrations.AddField(
            model_name="client",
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
            model_name="client",
            name="state",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AlterField(
            model_name="client",
            name="postal_code",
            field=models.CharField(blank=True, max_length=32, verbose_name="ZIP code"),
        ),
        migrations.AddField(
            model_name="clientsite",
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
            model_name="clientsite",
            name="state",
            field=models.CharField(blank=True, max_length=80),
        ),
        migrations.AlterField(
            model_name="clientsite",
            name="postal_code",
            field=models.CharField(blank=True, max_length=32, verbose_name="ZIP code"),
        ),
        migrations.RunPython(migrations.RunPython.noop, require_empty_countries),
    ]
