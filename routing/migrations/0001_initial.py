import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("decision_tables", "0001_initial"),
        ("desk", "0009_emergency_restricted_ticket"),
        ("teams", "0003_ticket_terminology"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Rule",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("position", models.PositiveIntegerField()),
                ("retired", models.BooleanField(default=False)),
            ],
            options={
                "ordering": ["position", "pk"],
            },
        ),
        migrations.CreateModel(
            name="RuleRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("number", models.PositiveIntegerField()),
                ("name", models.CharField(max_length=120)),
                (
                    "event",
                    models.CharField(
                        choices=[
                            ("created", "Ticket raised"),
                            ("assigned", "Assignment changed"),
                            ("status", "Status changed"),
                            ("priority", "Priority changed"),
                            ("category", "Category changed"),
                            ("client_reply", "Client replied"),
                            ("answer", "Form answer corrected"),
                            ("target", "Service target passed"),
                            ("elapsed", "Time in state passed"),
                        ],
                        max_length=16,
                    ),
                ),
                ("conditions", models.JSONField()),
                (
                    "priority",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("low", "Low"),
                            ("normal", "Normal"),
                            ("high", "High"),
                            ("urgent", "Urgent"),
                        ],
                        max_length=12,
                    ),
                ),
                ("stop", models.BooleanField(default=False)),
                ("note", models.TextField(blank=True)),
                ("notify", models.JSONField(default=list)),
                ("timer", models.JSONField(default=dict)),
                ("reason", models.TextField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("position", models.PositiveIntegerField()),
                (
                    "operation",
                    models.CharField(
                        choices=[
                            ("created", "Added"),
                            ("changed", "Changed"),
                            ("moved", "Moved"),
                            ("retired", "Retired"),
                        ],
                        max_length=12,
                    ),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL
                    ),
                ),
                (
                    "rule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="routing.rule",
                    ),
                ),
                (
                    "table",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="decision_tables.decisiontable",
                    ),
                ),
                (
                    "team",
                    models.ForeignKey(
                        null=True, on_delete=django.db.models.deletion.PROTECT, to="teams.team"
                    ),
                ),
            ],
            options={
                "ordering": ["-number"],
            },
        ),
        migrations.AddField(
            model_name="rule",
            name="current",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="routing.rulerevision",
            ),
        ),
        migrations.CreateModel(
            name="RuleRun",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "event",
                    models.CharField(
                        choices=[
                            ("created", "Ticket raised"),
                            ("assigned", "Assignment changed"),
                            ("status", "Status changed"),
                            ("priority", "Priority changed"),
                            ("category", "Category changed"),
                            ("client_reply", "Client replied"),
                            ("answer", "Form answer corrected"),
                            ("target", "Service target passed"),
                            ("elapsed", "Time in state passed"),
                        ],
                        max_length=16,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("matched", models.BooleanField()),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("applied", "Applied"),
                            ("unmatched", "Conditions did not match"),
                            ("inactive", "Team inactive"),
                            ("no_row", "No matching table row"),
                            ("kept", "Kept the team chosen by staff"),
                            ("closed", "Ticket closed"),
                        ],
                        max_length=16,
                    ),
                ),
                (
                    "priority",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("low", "Low"),
                            ("normal", "Normal"),
                            ("high", "High"),
                            ("urgent", "Urgent"),
                        ],
                        max_length=12,
                    ),
                ),
                ("noted", models.BooleanField(default=False)),
                ("notified", models.PositiveIntegerField(default=0)),
                ("occurrence", models.CharField(blank=True, max_length=128)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL
                    ),
                ),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="rule_runs",
                        to="desk.servicerequest",
                    ),
                ),
                (
                    "revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="runs",
                        to="routing.rulerevision",
                    ),
                ),
                (
                    "rule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="runs",
                        to="routing.rule",
                    ),
                ),
                (
                    "table_row",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="decision_tables.decisiontablerow",
                    ),
                ),
                (
                    "table_version",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="decision_tables.decisiontableversion",
                    ),
                ),
                (
                    "team",
                    models.ForeignKey(
                        null=True, on_delete=django.db.models.deletion.PROTECT, to="teams.team"
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at", "-pk"],
            },
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.UniqueConstraint(
                fields=("rule", "number"), name="routing_revision_number"
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("number__gt", 0)), name="routing_positive_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("reason", ""), _negated=True), models.Q(("name", ""), _negated=True)
                ),
                name="routing_attribution",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "event__in",
                        [
                            "created",
                            "assigned",
                            "status",
                            "priority",
                            "category",
                            "client_reply",
                            "answer",
                            "target",
                            "elapsed",
                        ],
                    )
                ),
                name="routing_known_event",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("operation__in", ["created", "changed", "moved", "retired"])),
                name="routing_known_operation",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("table__isnull", True),
                    models.Q(("priority", ""), ("team__isnull", True)),
                    _connector="OR",
                ),
                name="routing_one_destination",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("event", "created"), _negated=True),
                    models.Q(("note", ""), ("notify", [])),
                    _connector="OR",
                ),
                name="routing_intake_actions",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("priority", ""),
                    ("priority__in", ["low", "normal", "high", "urgent"]),
                    _connector="OR",
                ),
                name="routing_known_priority",
            ),
        ),
        migrations.AddConstraint(
            model_name="rule",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("position", 0), ("retired", True)),
                    models.Q(("position__gt", 0), ("retired", False)),
                    _connector="OR",
                ),
                name="routing_rule_live_position",
            ),
        ),
        migrations.AddIndex(
            model_name="rulerun",
            index=models.Index(fields=["rule", "-created_at", "-id"], name="routing_runs_latest"),
        ),
        migrations.AddConstraint(
            model_name="rulerun",
            constraint=models.UniqueConstraint(
                condition=models.Q(("occurrence", ""), _negated=True),
                fields=("rule", "request", "occurrence"),
                name="routing_one_run_per_occurrence",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "outcome__in",
                        ["applied", "unmatched", "inactive", "no_row", "kept", "closed"],
                    )
                ),
                name="routing_known_outcome",
            ),
        ),
        migrations.AddConstraint(
            model_name="rulerun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("noted", False), ("notified", 0), ("priority", ""), ("team__isnull", True)
                    ),
                    models.Q(("matched", True), ("outcome", "applied")),
                    _connector="OR",
                ),
                name="routing_actions_only_on_match",
            ),
        ),
    ]
