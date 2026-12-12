"""A signed return is final, under the existing document_version_guard for withdrawn versions."""

import django.db.models.deletion
from django.db import migrations, models

SQL = """
CREATE FUNCTION documents_version_rejection_guard() RETURNS trigger AS $$
BEGIN
  IF NEW.rejection_id IS NULL THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'INSERT' OR OLD.state <> 'in_review'
     OR NEW.state <> 'withdrawn' OR NEW.approval_id IS NOT NULL
     OR NOT EXISTS (
       SELECT 1 FROM core_signoff s
        WHERE s.id = NEW.rejection_id AND s.version = 2
          AND s.kind = 'document_approval' AND s.meaning = 'rejected'
          AND s.record_type = 'documents.version' AND s.record_id = NEW.id
          AND s.signed_by_id = NEW.withdrawn_by_id AND s.signed_at = NEW.withdrawn_at
          AND s.content::jsonb #>> '{record,reason}' = NEW.withdrawal_reason
          AND s.content::jsonb #>> '{record,version,file,sha256}' = NEW.sha256
          AND s.content::jsonb #>> '{record,document,id}' = NEW.document_id::text
     ) THEN
    RAISE EXCEPTION 'A return from review requires its own signed rejection and reason';
  END IF;
  RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_version_rejection_guard BEFORE INSERT OR UPDATE ON documents_version
FOR EACH ROW EXECUTE FUNCTION documents_version_rejection_guard();
"""

REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM documents_version WHERE rejection_id IS NOT NULL) THEN
    RAISE EXCEPTION 'Signed returns exist: migration documents 0006 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER document_version_rejection_guard ON documents_version;
DROP FUNCTION documents_version_rejection_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("documents", "0005_reading_roles"), ("core", "0017_signing")]

    operations = [
        migrations.AddField(
            model_name="version",
            name="rejection",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="core.signoff",
            ),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
