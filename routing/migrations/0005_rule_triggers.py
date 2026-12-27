"""A run names the actual event, which may be any trigger on its immutable revision."""

from django.db import migrations, models

# As in 0002, prove that the run used this rule's own revision and decision table.
# Restore the original check on reversal while the additional column still exists.
CHECK_RUN = """
CREATE OR REPLACE FUNCTION check_ticket_rule_run() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM routing_rulerevision v
         WHERE v.id = NEW.revision_id AND v.rule_id = NEW.rule_id
           AND (v.event = NEW.event {other_events})
           AND v.operation <> 'retired'
           AND (NEW.table_version_id IS NULL OR EXISTS (
               SELECT 1 FROM decision_tables_decisiontableversion d
               WHERE d.id = NEW.table_version_id AND d.table_id = v.table_id
           ))
           AND (NEW.table_row_id IS NULL OR EXISTS (
               SELECT 1 FROM decision_tables_decisiontablerow t
               WHERE t.id = NEW.table_row_id AND t.version_id = NEW.table_version_id
           ))
    ) THEN
        RAISE EXCEPTION 'A ticket rule run must name the revision and table row it used';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

GUARDS = """
CREATE FUNCTION check_ticket_triggers() RETURNS trigger AS $$
BEGIN
    IF (NEW.triggers <> '[]' OR NEW.notify <> '[]')
        AND EXISTS (SELECT 1 FROM routing_rule WHERE id = NEW.rule_id AND placement)
    THEN
        RAISE EXCEPTION 'A placement only assigns a team at intake';
    END IF;
    IF NEW.triggers <> '[]' AND (
        jsonb_typeof(NEW.triggers) <> 'array'
        OR jsonb_array_length(NEW.triggers) > 20
        OR (NEW.triggers->0->>'event') IS DISTINCT FROM NEW.event
        OR COALESCE(NEW.triggers->0->'timer', '{}') <> NEW.timer
        OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.triggers) t
            WHERE COALESCE(t->>'event', '') NOT IN (
                'created', 'priority', 'category', 'status', 'assigned', 'client_reply',
                'answer', 'approval', 'elapsed', 'target'
            )
        )
    ) THEN
        RAISE EXCEPTION 'Invalid ticket rule triggers';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER routing_check_triggers BEFORE INSERT ON routing_rulerevision
FOR EACH ROW EXECUTE FUNCTION check_ticket_triggers();
""" + CHECK_RUN.format(
    other_events="OR v.triggers @> jsonb_build_array(jsonb_build_object('event', NEW.event))"
)

REVERSE = """
LOCK TABLE routing_rule, routing_rulerevision, routing_rulerun IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM routing_rulerevision
        WHERE triggers <> '[]' OR (event = 'created' AND notify <> '[]')
    ) THEN
        RAISE EXCEPTION 'Keep ticket rule triggers and their history. Reversal is refused.';
    END IF;
END $$;
DROP TRIGGER routing_check_triggers ON routing_rulerevision;
DROP FUNCTION check_ticket_triggers();
""" + CHECK_RUN.format(other_events="")


class Migration(migrations.Migration):
    dependencies = [("routing", "0004_approval_event")]

    operations = [
        migrations.RemoveConstraint(
            model_name="rulerevision",
            name="routing_intake_actions",
        ),
        migrations.AddField(
            model_name="rulerevision",
            name="triggers",
            field=models.JSONField(default=list),
        ),
        migrations.AddConstraint(
            model_name="rulerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(note="")
                | (
                    ~models.Q(event="created")
                    & ~models.Q(triggers__contains=[{"event": "created"}])
                ),
                name="routing_intake_actions",
            ),
        ),
        migrations.RunSQL(GUARDS, REVERSE),
    ]
