"""Allow each side of a release decision to use its own signature generation."""

from django.db import migrations

# Replace only the function. The existing trigger stays attached throughout.
GUARD = """
CREATE OR REPLACE FUNCTION eval_decision_guard() RETURNS trigger AS $$
DECLARE
  first_id bigint;
  second_id bigint;
  first_capacity text;
  facts jsonb;
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'Release decisions are permanent'; END IF;
  IF TG_OP = 'INSERT' THEN
    IF num_nonnulls(NEW.owner_sign_off_id, NEW.quality_sign_off_id) <> 1 THEN
      RAISE EXCEPTION 'A release decision starts with one signature';
    END IF;
    first_capacity := CASE WHEN NEW.owner_sign_off_id IS NULL THEN 'quality' ELSE 'owner' END;
    first_id := COALESCE(NEW.owner_sign_off_id, NEW.quality_sign_off_id);
  ELSE
    IF (to_jsonb(OLD) - 'owner_sign_off_id' - 'quality_sign_off_id')
       IS DISTINCT FROM (to_jsonb(NEW) - 'owner_sign_off_id' - 'quality_sign_off_id')
       OR num_nonnulls(OLD.owner_sign_off_id, OLD.quality_sign_off_id) <> 1
       OR num_nonnulls(NEW.owner_sign_off_id, NEW.quality_sign_off_id) <> 2
       OR (OLD.owner_sign_off_id IS NOT NULL AND NEW.owner_sign_off_id <> OLD.owner_sign_off_id)
       OR (OLD.quality_sign_off_id IS NOT NULL AND NEW.quality_sign_off_id <> OLD.quality_sign_off_id)
    THEN RAISE EXCEPTION 'Only the outstanding signature may be added'; END IF;
    first_capacity := CASE WHEN OLD.owner_sign_off_id IS NULL THEN 'quality' ELSE 'owner' END;
    first_id := COALESCE(OLD.owner_sign_off_id, OLD.quality_sign_off_id);
    second_id := CASE WHEN OLD.owner_sign_off_id IS NULL THEN NEW.owner_sign_off_id ELSE NEW.quality_sign_off_id END;
  END IF;
  SELECT content::jsonb -> 'record' INTO facts FROM core_signoff
    WHERE id = first_id AND record_type = 'labeval.softwareversion' AND record_id = NEW.version_id
      AND {first};
  IF NOT FOUND OR facts IS NULL OR NOT facts @> jsonb_build_object(
        'version', jsonb_build_object('version_id', NEW.version_id),
        'revision', NEW.revision, 'outcome', NEW.outcome, 'limits', NEW.limits,
        'reason', NEW.reason, 'first_capacity', first_capacity)
      OR NOT EXISTS (
        SELECT 1 FROM labeval_softwareversion v JOIN labeval_softwaresystem s ON v.system_id = s.id
          WHERE v.id = NEW.version_id AND v.status = 'validating'
            AND s.revision = NEW.revision + CASE WHEN TG_OP = 'UPDATE' THEN 1 ELSE 0 END
            AND facts -> 'owner_id' = to_jsonb(s.owner_id)
            AND (NEW.owner_sign_off_id IS NULL OR s.owner_id = (
              SELECT signed_by_id FROM core_signoff WHERE id = NEW.owner_sign_off_id
            ))
      ) THEN RAISE EXCEPTION 'Release decision does not match the signed record'; END IF;
  IF second_id IS NOT NULL AND (second_id = first_id OR NOT EXISTS (
    SELECT 1 FROM core_signoff WHERE id = second_id AND record_type = 'labeval.softwareversion'
      AND record_id = NEW.version_id AND {second}
      AND content::jsonb -> 'record' = facts
  )) THEN RAISE EXCEPTION 'Both signatures must cover the same decision'; END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

LEGACY = "meaning = CASE WHEN NEW.outcome = 'rejected' THEN 'reviewed' ELSE 'approved' END"
CHECK = """meaning = CASE WHEN NEW.outcome <> 'rejected' THEN 'approved'
                         WHEN version = 1 THEN 'reviewed' ELSE 'rejected' END
      AND (version = 1 OR (version = 2 AND kind = 'eval_release'
                            AND record_revision = NEW.revision + {step}))"""
FORWARD = GUARD.format(first=CHECK.format(step=0), second=CHECK.format(step=1))
REVERSE = """
LOCK TABLE labeval_releasedecision IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT FROM labeval_releasedecision d
             JOIN core_signoff s ON s.id IN (d.owner_sign_off_id, d.quality_sign_off_id)
             WHERE s.version = 2) THEN
    RAISE EXCEPTION 'Software release signatures exist. Migration 0006 cannot be reversed.';
  END IF;
END
$$;
""" + GUARD.format(first=LEGACY, second=LEGACY)


class Migration(migrations.Migration):
    dependencies = [("core", "0017_signing"), ("labeval", "0005_history")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
