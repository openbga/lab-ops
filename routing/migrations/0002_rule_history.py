"""A publication cannot point at another rule's revision or rewrite an earlier run."""

from django.db import migrations

SQL = """
CREATE TRIGGER routing_revision_immutable BEFORE UPDATE OR DELETE ON routing_rulerevision
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER routing_run_immutable BEFORE UPDATE OR DELETE ON routing_rulerun
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER routing_rule_no_delete BEFORE DELETE ON routing_rule
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION check_ticket_rule() RETURNS trigger AS $$
DECLARE
    rule_key bigint;
BEGIN
    -- The rule and revision reference one another. Check the committed shape, including
    -- the first publication, after the head and its revision have both been written.
    IF TG_TABLE_NAME = 'routing_rule' THEN
        rule_key := NEW.id;
        IF TG_OP = 'UPDATE' AND OLD.retired THEN
            RAISE EXCEPTION 'A retired ticket rule is final';
        END IF;
    ELSE
        rule_key := NEW.rule_id;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM routing_rule r
          JOIN routing_rulerevision v ON v.id = r.current_id AND v.rule_id = r.id
         WHERE r.id = rule_key AND r.retired = (v.operation = 'retired')
           AND v.number = (SELECT MAX(number) FROM routing_rulerevision WHERE rule_id = r.id)
    ) THEN
        RAISE EXCEPTION 'The ticket rule must name its latest revision';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER routing_rule_published AFTER INSERT OR UPDATE ON routing_rule
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_ticket_rule();
CREATE CONSTRAINT TRIGGER routing_revision_published AFTER INSERT ON routing_rulerevision
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_ticket_rule();

CREATE FUNCTION check_ticket_rule_run() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM routing_rulerevision v
         WHERE v.id = NEW.revision_id AND v.rule_id = NEW.rule_id AND v.event = NEW.event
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
CREATE TRIGGER routing_run_attribution BEFORE INSERT ON routing_rulerun
FOR EACH ROW EXECUTE FUNCTION check_ticket_rule_run();
"""
REVERSE = """
LOCK TABLE routing_rule, routing_rulerevision, routing_rulerun IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM routing_rule) THEN
        RAISE EXCEPTION 'Keep ticket rules and their history. Reversal is refused.';
    END IF;
END $$;
DROP TRIGGER routing_run_attribution ON routing_rulerun;
DROP FUNCTION check_ticket_rule_run();
DROP TRIGGER routing_rule_published ON routing_rule;
DROP TRIGGER routing_revision_published ON routing_rulerevision;
DROP FUNCTION check_ticket_rule();
DROP TRIGGER routing_rule_no_delete ON routing_rule;
DROP TRIGGER routing_run_immutable ON routing_rulerun;
DROP TRIGGER routing_revision_immutable ON routing_rulerevision;
"""


class Migration(migrations.Migration):
    dependencies = [("routing", "0001_initial"), ("core", "0002_history_immutable")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
