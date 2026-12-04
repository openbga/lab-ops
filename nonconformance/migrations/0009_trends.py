"""Trend rules, the trends they reach and the records each trend counted (nonconformance.trends).

The database keeps their history: a rule is never deleted, what it counts (its sources and
grouping) and who wrote it never change, and a retired rule does not change; a trend is never
deleted, what it counted (the rule as it stood, its group, period and count) never changes, and its
CAPA decision is recorded once; a trend commits with exactly its count of counted records, each
repeating the trend's own rule, and a counted record never changes or goes, nor is one added later.
Reversing this migration is refused while any rule exists, checked with the three tables locked,
so a rule saved meanwhile is waited for.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

SQL = """
CREATE OR REPLACE FUNCTION nonconformance_trend_rule_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Trend rules cannot be deleted; a rule is retired';
  END IF;
  IF (NEW.sources, NEW.grouping, NEW.created_by_id, NEW.created_at)
     IS DISTINCT FROM (OLD.sources, OLD.grouping, OLD.created_by_id, OLD.created_at) THEN
    RAISE EXCEPTION 'What a trend rule counts is fixed when it is written';
  END IF;
  IF OLD.retired_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'A retired trend rule cannot be changed';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_trend_rule_history
  BEFORE UPDATE OR DELETE ON nonconformance_trendrule
  FOR EACH ROW EXECUTE FUNCTION nonconformance_trend_rule_guard();

CREATE OR REPLACE FUNCTION nonconformance_trend_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Trends cannot be deleted';
  END IF;
  IF (NEW.rule_id, NEW.rule_revision, NEW.rule_name, NEW.sources, NEW.grouping, NEW.period_days,
      NEW.threshold, NEW.group_key, NEW.group_source, NEW.group_area, NEW.counted_from,
      NEW.reached_at, NEW.count, NEW.raised_by_id)
     IS DISTINCT FROM
     (OLD.rule_id, OLD.rule_revision, OLD.rule_name, OLD.sources, OLD.grouping, OLD.period_days,
      OLD.threshold, OLD.group_key, OLD.group_source, OLD.group_area, OLD.counted_from,
      OLD.reached_at, OLD.count, OLD.raised_by_id)
     OR (OLD.number <> '' AND NEW.number IS DISTINCT FROM OLD.number) THEN
    RAISE EXCEPTION 'What a trend counted cannot be changed';
  END IF;
  IF OLD.decision <> ''
     AND (NEW.decision, NEW.capa_id, NEW.decision_note, NEW.decided_by_id, NEW.decided_at)
         IS DISTINCT FROM
         (OLD.decision, OLD.capa_id, OLD.decision_note, OLD.decided_by_id, OLD.decided_at) THEN
    RAISE EXCEPTION 'A trend''s CAPA decision is recorded once';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_trend_history
  BEFORE UPDATE OR DELETE ON nonconformance_trend
  FOR EACH ROW EXECUTE FUNCTION nonconformance_trend_guard();

-- A counted record repeats its trend's rule, and a trend takes at most its count of them: the
-- trend is locked while the rows already counted are read, so two inserts for one trend take
-- turns (the service adds them all in the transaction that records the trend).
CREATE OR REPLACE FUNCTION nonconformance_trend_count_guard() RETURNS trigger AS $$
DECLARE
  owner_rule bigint;
  allowed integer;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'The records a trend counted cannot be changed or removed';
  END IF;
  SELECT rule_id, count INTO owner_rule, allowed
    FROM nonconformance_trend WHERE id = NEW.trend_id FOR UPDATE;
  IF owner_rule IS DISTINCT FROM NEW.rule_id THEN
    RAISE EXCEPTION 'A counted record repeats the rule of its trend';
  END IF;
  IF (SELECT count(*) FROM nonconformance_trendcount WHERE trend_id = NEW.trend_id) >= allowed THEN
    RAISE EXCEPTION 'A trend counted only the records it counted when it was reached';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_trend_count_history
  BEFORE INSERT OR UPDATE OR DELETE ON nonconformance_trendcount
  FOR EACH ROW EXECUTE FUNCTION nonconformance_trend_count_guard();

-- A trend commits with exactly its count of counted records (checked when its transaction
-- commits), so with the guard above none is ever added after the transaction that recorded it.
CREATE OR REPLACE FUNCTION nonconformance_trend_complete() RETURNS trigger AS $$
BEGIN
  IF (SELECT count(*) FROM nonconformance_trendcount WHERE trend_id = NEW.id) <> NEW.count THEN
    RAISE EXCEPTION 'A trend is recorded with exactly the records it counted';
  END IF;
  RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER nonconformance_trend_complete
  AFTER INSERT ON nonconformance_trend DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW EXECUTE FUNCTION nonconformance_trend_complete();
"""

# The tables are locked before the check, so a rule being saved meanwhile is waited for and seen.
REVERSE = """
LOCK TABLE nonconformance_trendrule, nonconformance_trend, nonconformance_trendcount
  IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM nonconformance_trendrule) THEN
    RAISE EXCEPTION 'Trend rules exist: migration nonconformance 0009 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER nonconformance_trend_complete ON nonconformance_trend;
DROP FUNCTION nonconformance_trend_complete();
DROP TRIGGER nonconformance_trend_count_history ON nonconformance_trendcount;
DROP FUNCTION nonconformance_trend_count_guard();
DROP TRIGGER nonconformance_trend_history ON nonconformance_trend;
DROP FUNCTION nonconformance_trend_guard();
DROP TRIGGER nonconformance_trend_rule_history ON nonconformance_trendrule;
DROP FUNCTION nonconformance_trend_rule_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("nonconformance", "0008_capa_planned_check"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Trend",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "number",
                    models.CharField(
                        blank=True,
                        editable=False,
                        help_text="TRD- and six digits from the record's sequence; means nothing else.",
                        max_length=20,
                    ),
                ),
                ("rule_revision", models.PositiveIntegerField()),
                ("rule_name", models.CharField(max_length=120)),
                ("sources", models.JSONField(blank=True, default=list)),
                (
                    "grouping",
                    models.CharField(
                        choices=[
                            ("area", "By area"),
                            ("source", "By source"),
                            ("area_source", "By area and source"),
                            ("all", "All together"),
                        ],
                        max_length=20,
                    ),
                ),
                ("period_days", models.PositiveSmallIntegerField()),
                ("threshold", models.PositiveSmallIntegerField()),
                ("group_key", models.TextField(blank=True)),
                (
                    "group_source",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("complaint", "Complaint"),
                            ("internal", "Found internally"),
                            ("audit", "Audit finding"),
                            ("proficiency", "Proficiency testing"),
                            ("equipment", "Equipment"),
                            ("external_assessment", "External assessment"),
                            ("improvement", "Preventive action or improvement"),
                            ("other", "Other"),
                        ],
                        max_length=30,
                    ),
                ),
                ("group_area", models.CharField(blank=True, max_length=80)),
                ("counted_from", models.DateField(verbose_name="first day counted")),
                ("reached_at", models.DateTimeField()),
                ("count", models.PositiveIntegerField()),
                (
                    "decision",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("capa_opened", "CAPA opened"),
                            ("capa_linked", "Linked to a CAPA"),
                            ("no_capa", "No CAPA"),
                        ],
                        max_length=20,
                    ),
                ),
                ("decision_note", models.TextField(blank=True, max_length=2000)),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "capa",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="trends",
                        to="nonconformance.capa",
                    ),
                ),
                (
                    "decided_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "raised_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "trend reached",
                "verbose_name_plural": "trends reached",
                "ordering": ["-reached_at", "-pk"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="TrendRule",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=120)),
                ("sources", models.JSONField(blank=True, default=list)),
                (
                    "grouping",
                    models.CharField(
                        choices=[
                            ("area", "By area"),
                            ("source", "By source"),
                            ("area_source", "By area and source"),
                            ("all", "All together"),
                        ],
                        max_length=20,
                    ),
                ),
                ("period_days", models.PositiveSmallIntegerField(verbose_name="period in days")),
                ("threshold", models.PositiveSmallIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("changed_at", models.DateTimeField(blank=True, null=True)),
                ("retired_at", models.DateTimeField(blank=True, null=True)),
                ("retire_reason", models.TextField(blank=True, max_length=2000)),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "retired_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "trend rule",
                "ordering": ["name", "pk"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="TrendCount",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "nonconformance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="trend_counts",
                        to="nonconformance.nonconformance",
                    ),
                ),
                (
                    "trend",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="counted",
                        to="nonconformance.trend",
                    ),
                ),
                (
                    "rule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="nonconformance.trendrule",
                    ),
                ),
            ],
            options={
                "verbose_name": "record counted in a trend",
                "ordering": ["pk"],
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="trend",
            name="rule",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="trends",
                to="nonconformance.trendrule",
            ),
        ),
        migrations.AddConstraint(
            model_name="trendrule",
            constraint=models.CheckConstraint(
                condition=models.Q(("period_days__gte", 1), ("period_days__lte", 365)),
                name="trend_rule_period",
            ),
        ),
        migrations.AddConstraint(
            model_name="trendrule",
            constraint=models.CheckConstraint(
                condition=models.Q(("threshold__gte", 2), ("threshold__lte", 999)),
                name="trend_rule_threshold",
            ),
        ),
        migrations.AddConstraint(
            model_name="trendrule",
            constraint=models.CheckConstraint(
                condition=models.Q(("grouping__in", ["area", "source", "area_source", "all"])),
                name="trend_rule_grouping",
            ),
        ),
        migrations.AddConstraint(
            model_name="trendrule",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "name__regex",
                        "[^\t\n\x0b\x0c\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]",
                    )
                ),
                name="trend_rule_name",
            ),
        ),
        migrations.AddConstraint(
            model_name="trendrule",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("retire_reason", ""),
                        ("retired_at__isnull", True),
                        ("retired_by__isnull", True),
                    ),
                    models.Q(
                        (
                            "retire_reason__regex",
                            "[^\t\n\x0b\x0c\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]",
                        ),
                        ("retired_at__isnull", False),
                        ("retired_by__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="trend_rule_retired_complete",
            ),
        ),
        migrations.AddConstraint(
            model_name="trendcount",
            constraint=models.UniqueConstraint(
                fields=("rule", "nonconformance"), name="trend_counted_once_per_rule"
            ),
        ),
        migrations.AddIndex(
            model_name="trend",
            index=models.Index(fields=["decision", "reached_at"], name="trend_decision_idx"),
        ),
        migrations.AddConstraint(
            model_name="trend",
            constraint=models.UniqueConstraint(
                condition=models.Q(("decision", "")),
                fields=("rule", "group_key"),
                name="trend_one_waiting",
            ),
        ),
        migrations.AddConstraint(
            model_name="trend",
            constraint=models.CheckConstraint(
                condition=models.Q(("count__gte", 1)), name="trend_count"
            ),
        ),
        migrations.AddConstraint(
            model_name="trend",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("capa__isnull", True),
                        ("decision", ""),
                        ("decision_note", ""),
                        ("decided_at__isnull", True),
                        ("decided_by__isnull", True),
                    ),
                    models.Q(
                        ("capa__isnull", False),
                        ("decided_at__isnull", False),
                        ("decided_by__isnull", False),
                        ("decision__in", ("capa_opened", "capa_linked")),
                    ),
                    models.Q(
                        ("capa__isnull", True),
                        ("decided_at__isnull", False),
                        ("decided_by__isnull", False),
                        ("decision", "no_capa"),
                        (
                            "decision_note__regex",
                            "[^\t\n\x0b\x0c\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]",
                        ),
                    ),
                    _connector="OR",
                ),
                name="trend_decision_complete",
            ),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
