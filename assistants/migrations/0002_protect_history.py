"""Keep the approved scope, ended connections and content-free history attributable."""

from django.db import migrations

SQL = """
CREATE TRIGGER assistant_activity_history BEFORE UPDATE OR DELETE ON assistants_activity
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER assistant_connection_history BEFORE DELETE ON assistants_connection
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION keep_assistant_approval() RETURNS trigger AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL OR
        (NEW.id, NEW.user_id, NEW.client_id, NEW.client_name, NEW.registration_id,
         NEW.redirect_uri, NEW.resource, NEW.tools, NEW.classes, NEW.patient,
         NEW.approved_at, NEW.expires_at)
        IS DISTINCT FROM
        (OLD.id, OLD.user_id, OLD.client_id, OLD.client_name, OLD.registration_id,
         OLD.redirect_uri, OLD.resource, OLD.tools, OLD.classes, OLD.patient,
         OLD.approved_at, OLD.expires_at) THEN
        RAISE EXCEPTION 'An approval cannot be changed or revived';
    END IF;
    IF (NEW.ended_at IS NULL AND (NEW.ended_by_id IS NOT NULL OR NEW.end_reason <> ''))
        OR (NEW.ended_at IS NOT NULL AND btrim(NEW.end_reason) = '') THEN
        RAISE EXCEPTION 'An ended connection needs a reason';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER assistant_approval_terms BEFORE UPDATE ON assistants_connection
    FOR EACH ROW EXECUTE FUNCTION keep_assistant_approval();

CREATE FUNCTION keep_assistant_credential() RETURNS trigger AS $$
BEGIN
    IF OLD.used_at IS NOT NULL OR NEW.used_at IS NULL OR
        (NEW.id, NEW.connection_id, NEW.digest, NEW.kind, NEW.challenge, NEW.created_at, NEW.expires_at)
        IS DISTINCT FROM
        (OLD.id, OLD.connection_id, OLD.digest, OLD.kind, OLD.challenge, OLD.created_at, OLD.expires_at)
    THEN
        RAISE EXCEPTION 'A connection credential can only be marked used once';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER assistant_credential_once BEFORE UPDATE ON assistants_credential
    FOR EACH ROW EXECUTE FUNCTION keep_assistant_credential();
"""

REVERSE = """
LOCK TABLE assistants_activity, assistants_connection, assistants_policy, assistants_client
    IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM assistants_activity)
        OR EXISTS (SELECT 1 FROM assistants_connection)
        OR EXISTS (SELECT 1 FROM assistants_policy)
        OR EXISTS (SELECT 1 FROM assistants_client) THEN
        RAISE EXCEPTION 'Cannot remove assistant access after a setting, registration or event';
    END IF;
END $$;
DROP TRIGGER assistant_credential_once ON assistants_credential;
DROP FUNCTION keep_assistant_credential();
DROP TRIGGER assistant_approval_terms ON assistants_connection;
DROP FUNCTION keep_assistant_approval();
DROP TRIGGER assistant_connection_history ON assistants_connection;
DROP TRIGGER assistant_activity_history ON assistants_activity;
"""


class Migration(migrations.Migration):
    dependencies = [("assistants", "0001_initial"), ("core", "0016_assistant_access")]
    operations = [migrations.RunSQL(SQL, REVERSE)]
