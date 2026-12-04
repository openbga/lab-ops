"""Recurrence watches and possible recurrences (nonconformance.recurrence), and the laboratory's
watch period on the CAPA settings.

The database keeps their history: a watch is never deleted, what it watches (its id, CAPA and closing,
period, start, last day, end and pairs) never changes, its CAPA is its closing's, and its early end
is recorded once, by the reopening service or, when a CAPA leaves Closed any other way (a release
before this one still serving during an upgrade), by the database at that moment; a possible recurrence is never deleted, what was marked (its id, the watch, the
record, its area and source, who marked it and when) never changes, and its decision is recorded once.
Reversing this migration is refused while any watch exists or a watch period is set, checked with
the tables locked, so a closing or a save of the settings meanwhile is waited for.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

SQL = """
CREATE OR REPLACE FUNCTION nonconformance_recurrence_watch_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Recurrence watches cannot be deleted';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.capa_id IS DISTINCT FROM
       (SELECT capa_id FROM nonconformance_capaclosing WHERE id = NEW.closing_id) THEN
      RAISE EXCEPTION 'A recurrence watch belongs to the CAPA of its closing';
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.id, NEW.capa_id, NEW.closing_id, NEW.period_days, NEW.started_at, NEW.ends_on,
      NEW.ends_at, NEW.zone, NEW.pairs)
     IS DISTINCT FROM
     (OLD.id, OLD.capa_id, OLD.closing_id, OLD.period_days, OLD.started_at, OLD.ends_on,
      OLD.ends_at, OLD.zone, OLD.pairs) THEN
    RAISE EXCEPTION 'What a recurrence watch watches cannot be changed';
  END IF;
  IF OLD.ended_at IS NOT NULL
     AND (NEW.ended_at, NEW.ended_by_id) IS DISTINCT FROM (OLD.ended_at, OLD.ended_by_id) THEN
    RAISE EXCEPTION 'The end of a recurrence watch is recorded once';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_recurrence_watch_history
  BEFORE INSERT OR UPDATE OR DELETE ON nonconformance_recurrencewatch
  FOR EACH ROW EXECUTE FUNCTION nonconformance_recurrence_watch_guard();

CREATE OR REPLACE FUNCTION nonconformance_possible_recurrence_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Possible recurrences cannot be deleted';
  END IF;
  IF (NEW.id, NEW.watch_id, NEW.nonconformance_id, NEW.area, NEW.source, NEW.marked_at,
      NEW.marked_by_id)
     IS DISTINCT FROM
     (OLD.id, OLD.watch_id, OLD.nonconformance_id, OLD.area, OLD.source, OLD.marked_at,
      OLD.marked_by_id)
  THEN
    RAISE EXCEPTION 'What was marked as a possible recurrence cannot be changed';
  END IF;
  IF OLD.decision <> ''
     AND (NEW.decision, NEW.decision_note, NEW.decided_by_id, NEW.decided_at)
         IS DISTINCT FROM
         (OLD.decision, OLD.decision_note, OLD.decided_by_id, OLD.decided_at) THEN
    RAISE EXCEPTION 'Whether it is a recurrence is recorded once';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_possible_recurrence_history
  BEFORE UPDATE OR DELETE ON nonconformance_possiblerecurrence
  FOR EACH ROW EXECUTE FUNCTION nonconformance_possible_recurrence_guard();

-- A CAPA that leaves Closed ends its watch still in force at that moment, whichever release wrote
-- the change: the reopening service ends it first and names who did (recurrence.end_watch); a
-- release before this one does not know watches, and nobody is named.
CREATE OR REPLACE FUNCTION nonconformance_capa_reopen_ends_watch() RETURNS trigger AS $$
DECLARE
  moment timestamptz := clock_timestamp();  -- read once: the watch running then is ended then
BEGIN
  IF OLD.status = 'closed' AND NEW.status <> 'closed' THEN
    -- Never before the watch began, should this server's clock be behind the one that closed it.
    UPDATE nonconformance_recurrencewatch
       SET ended_at = GREATEST(moment, started_at)
     WHERE capa_id = NEW.id AND ended_at IS NULL AND ends_at > moment;
  END IF;
  RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_capa_reopen_ends_watch
  AFTER UPDATE OF status ON nonconformance_capa
  FOR EACH ROW EXECUTE FUNCTION nonconformance_capa_reopen_ends_watch();
"""

# The watches' lock (recurrence.WATCH_LOCK) first, as every change that writes watches takes it, then
# the tables, the CAPAs' first, as a change locks a CAPA before what its closing or reopening writes:
# a closing, reopening or settings save meanwhile is waited for and seen, and never waits for this.
REVERSE = """
SELECT pg_advisory_xact_lock(5503788312949843299);
LOCK TABLE nonconformance_capa, nonconformance_capasettings, nonconformance_recurrencewatch,
  nonconformance_possiblerecurrence IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM nonconformance_recurrencewatch)
     OR EXISTS (
       SELECT 1 FROM nonconformance_capasettings WHERE recurrence_watch_days IS NOT NULL
     ) THEN
    RAISE EXCEPTION
      'Recurrence watches exist or a watch period is set: migration nonconformance 0010 cannot be '
      'reversed';
  END IF;
END
$$;
DROP TRIGGER nonconformance_capa_reopen_ends_watch ON nonconformance_capa;
DROP FUNCTION nonconformance_capa_reopen_ends_watch();
DROP TRIGGER nonconformance_possible_recurrence_history ON nonconformance_possiblerecurrence;
DROP FUNCTION nonconformance_possible_recurrence_guard();
DROP TRIGGER nonconformance_recurrence_watch_history ON nonconformance_recurrencewatch;
DROP FUNCTION nonconformance_recurrence_watch_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("nonconformance", "0009_trends"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PossibleRecurrence",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("area", models.CharField(max_length=80)),
                (
                    "source",
                    models.CharField(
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
                ("marked_at", models.DateTimeField()),
                (
                    "decision",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("recurrence", "A recurrence"),
                            ("not_recurrence", "Not a recurrence"),
                        ],
                        max_length=20,
                    ),
                ),
                ("decision_note", models.TextField(blank=True, max_length=2000)),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "verbose_name": "possible recurrence",
                "ordering": ["marked_at", "pk"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="RecurrenceWatch",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("period_days", models.PositiveSmallIntegerField()),
                ("started_at", models.DateTimeField()),
                ("ends_on", models.DateField(verbose_name="last day watched")),
                ("ends_at", models.DateTimeField()),
                ("zone", models.CharField(max_length=64)),
                ("pairs", models.JSONField(default=list)),
                ("ended_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "verbose_name": "recurrence watch",
                "verbose_name_plural": "recurrence watches",
                "ordering": ["started_at", "pk"],
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="capasettings",
            name="recurrence_watch_days",
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, verbose_name="recurrence watch in days"
            ),
        ),
        migrations.AddConstraint(
            model_name="capasettings",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("recurrence_watch_days__isnull", True),
                    models.Q(
                        ("recurrence_watch_days__gte", 1), ("recurrence_watch_days__lte", 730)
                    ),
                    _connector="OR",
                ),
                name="capa_settings_watch_days",
            ),
        ),
        migrations.AddField(
            model_name="possiblerecurrence",
            name="decided_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="possiblerecurrence",
            name="marked_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="possiblerecurrence",
            name="nonconformance",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="possible_recurrences",
                to="nonconformance.nonconformance",
            ),
        ),
        migrations.AddField(
            model_name="recurrencewatch",
            name="capa",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="recurrence_watches",
                to="nonconformance.capa",
            ),
        ),
        migrations.AddField(
            model_name="recurrencewatch",
            name="closing",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="recurrence_watch",
                to="nonconformance.capaclosing",
            ),
        ),
        migrations.AddField(
            model_name="recurrencewatch",
            name="ended_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="possiblerecurrence",
            name="watch",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="marks",
                to="nonconformance.recurrencewatch",
            ),
        ),
        migrations.AddConstraint(
            model_name="recurrencewatch",
            constraint=models.CheckConstraint(
                condition=models.Q(("period_days__gte", 1), ("period_days__lte", 730)),
                name="recurrence_watch_period",
            ),
        ),
        migrations.AddConstraint(
            model_name="recurrencewatch",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("ended_by__isnull", True), ("ended_at__isnull", False), _connector="OR"
                ),
                name="recurrence_watch_ended_complete",
            ),
        ),
        migrations.AddConstraint(
            model_name="recurrencewatch",
            constraint=models.CheckConstraint(
                condition=models.Q(("ends_at__gt", models.F("started_at"))),
                name="recurrence_watch_ends_after",
            ),
        ),
        migrations.AddConstraint(
            model_name="recurrencewatch",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("ended_at__isnull", True),
                    models.Q(
                        ("ended_at__gte", models.F("started_at")),
                        ("ended_at__lt", models.F("ends_at")),
                    ),
                    _connector="OR",
                ),
                name="recurrence_watch_ended_while_running",
            ),
        ),
        migrations.AddIndex(
            model_name="possiblerecurrence",
            index=models.Index(fields=["decision", "marked_at"], name="recurrence_decision_idx"),
        ),
        migrations.AddConstraint(
            model_name="possiblerecurrence",
            constraint=models.UniqueConstraint(
                fields=("watch", "nonconformance"), name="recurrence_marked_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="possiblerecurrence",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("decision", ""),
                        ("decision_note", ""),
                        ("decided_at__isnull", True),
                        ("decided_by__isnull", True),
                    ),
                    models.Q(
                        ("decided_at__isnull", False),
                        ("decided_by__isnull", False),
                        ("decision__in", ["recurrence", "not_recurrence"]),
                        (
                            "decision_note__regex",
                            "[^\t\n\x0b\x0c\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]",
                        ),
                    ),
                    _connector="OR",
                ),
                name="recurrence_decision_complete",
            ),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
