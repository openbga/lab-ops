from django.db import migrations, models

# Whether people need to read a version, recorded by the supervisor who uploads it. Versions
# uploaded before the question was asked keep None (not recorded): the column is added without a
# default, and only then given the default yes for the rows inserted after it, so a worker of the
# previous release, still serving during a deployment or after a code rollback, uploads a version
# that people need to read (the product's default) instead of failing. The database refuses a new
# version inserted without an answer (an explicit NULL) and any change to the answer, and an
# approval whose signed facts say another answer than the version's, or leave out the answer of a
# version that needs no new reading: a worker of the previous release, which signs without it,
# cannot approve such a version.
SQL = """
CREATE FUNCTION documents_version_reading_guard() RETURNS trigger AS $$
DECLARE
  signed json;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.needs_reading IS NULL THEN
      RAISE EXCEPTION 'A new document version records whether people need to read it';
    END IF;
  ELSIF NEW.needs_reading IS DISTINCT FROM OLD.needs_reading THEN
    RAISE EXCEPTION 'Whether people need to read a document version cannot be changed';
  END IF;
  IF NEW.approval_id IS NOT NULL
     AND (TG_OP = 'INSERT' OR NEW.approval_id IS DISTINCT FROM OLD.approval_id) THEN
    SELECT s.content::json -> 'record' -> 'version' -> 'needs_reading' INTO signed
      FROM core_signoff s WHERE s.id = NEW.approval_id;
    IF signed IS NULL THEN
      IF NEW.needs_reading IS FALSE THEN
        RAISE EXCEPTION 'An approval of a version that needs no new reading is signed with that answer';
      END IF;
    ELSIF signed::text IS DISTINCT FROM COALESCE(to_json(NEW.needs_reading)::text, 'null') THEN
      RAISE EXCEPTION 'An approval is signed with the version''s answer on reading';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_version_reading BEFORE INSERT OR UPDATE ON documents_version
FOR EACH ROW EXECUTE FUNCTION documents_version_reading_guard();
"""
# Reversing it would drop the recorded answers: refused while any version has one.
REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM documents_version WHERE needs_reading IS NOT NULL) THEN
    RAISE EXCEPTION 'Document versions record whether people need to read them: migration documents 0003 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER document_version_reading ON documents_version;
DROP FUNCTION documents_version_reading_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0002_review_periods"),
    ]

    operations = [
        migrations.AddField(
            model_name="version",
            name="needs_reading",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="version",
            name="needs_reading",
            field=models.BooleanField(blank=True, db_default=True, null=True),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
