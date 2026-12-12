from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0002_rule_account")]

    operations = [
        migrations.CreateModel(
            name="SignatureCheckState",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("last_attempt", models.JSONField(default=dict)),
                ("last_completed", models.JSONField(blank=True, default=dict)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("id", 1)), name="signature_check_single_row"
                    )
                ]
            },
        ),
    ]
