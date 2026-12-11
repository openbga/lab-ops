from django.db import migrations, models

import core.countries


class Migration(migrations.Migration):
    dependencies = [
        ("desk", "0009_emergency_restricted_ticket"),
        ("clients", "0009_countries"),
        ("locations", "0001_initial"),
        ("teams", "0004_team_laboratory"),
    ]

    operations = [
        migrations.AddField(
            model_name="servicerequest",
            name="country",
            field=models.CharField(
                max_length=2,
                choices=core.countries.country_choices,
                blank=True,
                default="",
                db_default="",
            ),
        ),
        migrations.AddField(
            model_name="servicerequest",
            name="region",
            field=models.ForeignKey(
                "locations.Region",
                null=True,
                blank=True,
                on_delete=models.PROTECT,
                related_name="requests",
            ),
        ),
        # Before performing laboratories every ticket belonged to the one laboratory
        # that locations.0001 creates from the profile. Never infer a historical country.
        migrations.AddField(
            model_name="servicerequest",
            name="laboratory",
            field=models.ForeignKey(
                "locations.PerformingLaboratory",
                on_delete=models.PROTECT,
                related_name="requests",
                default=1,
            ),
            preserve_default=False,
        ),
    ]
