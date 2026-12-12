from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("audit_review", "0010_merge_0009_inbound_0009_unified_review_signatures"),
    ]

    operations = [
        migrations.CreateModel(
            name="AccessReviewSchedule",
            fields=[
                (
                    "scope",
                    models.CharField(
                        choices=[("staff", "Staff accounts"), ("portal", "Client portal accounts")],
                        max_length=12,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("first_due", models.DateField(blank=True, null=True)),
                ("interval_days", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("revision", models.PositiveIntegerField(default=0)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("scope__in", ["staff", "portal"])),
                        name="access_schedule_scope",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("first_due__isnull", True), ("interval_days__isnull", True)),
                            models.Q(
                                ("interval_days__isnull", False), ("interval_days__range", (1, 366))
                            ),
                            _connector="OR",
                        ),
                        name="access_schedule_interval",
                    ),
                ],
            },
        ),
    ]
