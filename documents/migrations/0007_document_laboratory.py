"""Documents issued before laboratory selection apply across the organization."""

import django.db.models.deletion
from django.db import migrations, models

SQL = """
CREATE FUNCTION document_laboratory_guard() RETURNS trigger AS $$
BEGIN
  IF OLD.retired_on IS NOT NULL OR EXISTS (
    SELECT 1 FROM documents_version WHERE document_id = OLD.id
    AND (approval_id IS NOT NULL OR rejection_id IS NOT NULL)
  ) OR EXISTS (
    SELECT 1 FROM documents_readingassignment
    WHERE document_id = OLD.id AND removed_at IS NULL
  ) THEN
    RAISE EXCEPTION 'The performing laboratory is fixed for this document';
  END IF;
  RETURN NEW;
END
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_laboratory_guard BEFORE UPDATE OF laboratory_id ON documents_document
FOR EACH ROW WHEN (OLD.laboratory_id IS DISTINCT FROM NEW.laboratory_id)
EXECUTE FUNCTION document_laboratory_guard();
"""

REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM documents_document WHERE laboratory_id IS NOT NULL) THEN
    RAISE EXCEPTION 'Documents name a laboratory: migration documents 0007 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER document_laboratory_guard ON documents_document;
DROP FUNCTION document_laboratory_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0006_signed_returns"),
        ("locations", "0002_laboratory_profiles"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="laboratory",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="locations.performinglaboratory",
                verbose_name="Performing laboratory",
            ),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
