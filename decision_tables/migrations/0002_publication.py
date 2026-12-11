"""The current version belongs to this table, is its latest, and contains every row."""

from django.db import migrations

SQL = """
CREATE TRIGGER decision_table_no_delete BEFORE DELETE ON decision_tables_decisiontable
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION check_decision_publication() RETURNS trigger AS $$
DECLARE
    table_key bigint;
BEGIN
    -- Publication writes the table, version and rows in one transaction. Both
    -- the version insert and a change to the pointer must agree at commit.
    IF TG_TABLE_NAME = 'decision_tables_decisiontable' THEN
        table_key := NEW.id;
        IF TG_OP = 'UPDATE' AND NEW.name IS DISTINCT FROM OLD.name THEN
            RAISE EXCEPTION 'A decision table name is fixed';
        END IF;
    ELSE
        table_key := NEW.table_id;
        IF NEW.row_count = 0 OR NEW.row_count <> (
            SELECT count(*) FROM decision_tables_decisiontablerow WHERE version_id = NEW.id
        ) THEN
            RAISE EXCEPTION 'A decision table version needs all its rows';
        END IF;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM decision_tables_decisiontable t
          JOIN decision_tables_decisiontableversion v
            ON v.id = t.current_version_id AND v.table_id = t.id
         WHERE t.id = table_key
           AND v.number = (SELECT max(number) FROM decision_tables_decisiontableversion
                           WHERE table_id = t.id)
    ) THEN
        RAISE EXCEPTION 'A decision table must name its latest version';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER decision_table_published
AFTER INSERT OR UPDATE ON decision_tables_decisiontable
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_decision_publication();
CREATE CONSTRAINT TRIGGER decision_version_published
AFTER INSERT ON decision_tables_decisiontableversion
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_decision_publication();
"""

REVERSE = """
LOCK TABLE decision_tables_decisiontable, decision_tables_decisiontableversion,
           decision_tables_decisiontablerow IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM decision_tables_decisiontable) THEN
        RAISE EXCEPTION 'Keep decision tables and their history. Reversal is refused.';
    END IF;
END $$;
DROP TRIGGER decision_version_published ON decision_tables_decisiontableversion;
DROP TRIGGER decision_table_published ON decision_tables_decisiontable;
DROP FUNCTION check_decision_publication();
DROP TRIGGER decision_table_no_delete ON decision_tables_decisiontable;
"""


class Migration(migrations.Migration):
    dependencies = [("decision_tables", "0001_initial")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
