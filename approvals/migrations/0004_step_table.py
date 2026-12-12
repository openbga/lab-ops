"""A published table has an immutable purpose and form. Require both on each binding."""

from django.db import migrations

GUARD = """
CREATE FUNCTION require_approval_table() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM decision_tables_decisiontable
         WHERE id = NEW.table_id AND purpose = 'approvers' AND template_id = NEW.template_id
    ) THEN
        RAISE EXCEPTION 'A step needs an approval table for its own ticket form';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER approval_step_table BEFORE INSERT OR UPDATE OF table_id, template_id
ON approvals_step FOR EACH ROW WHEN (NEW.table_id IS NOT NULL)
EXECUTE FUNCTION require_approval_table();

-- CREATE TRIGGER also holds off writers while we verify any existing bindings.
DO $$ BEGIN
    IF EXISTS (
        SELECT FROM approvals_step s JOIN decision_tables_decisiontable t ON s.table_id = t.id
         WHERE t.purpose <> 'approvers' OR t.template_id IS DISTINCT FROM s.template_id
    ) THEN
        RAISE EXCEPTION 'An approval step already refers to an incompatible decision table';
    END IF;
END $$;
"""

REVERSE = """
DROP TRIGGER approval_step_table ON approvals_step;
DROP FUNCTION require_approval_table();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("approvals", "0003_reminder"),
        ("decision_tables", "0003_approvers"),
    ]
    operations = [migrations.RunSQL(GUARD, REVERSE)]
