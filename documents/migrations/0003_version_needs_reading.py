from django.db import migrations, models

# Whether people need to read a version, recorded by the supervisor who uploads it. Versions
# uploaded before the question was asked keep None (not recorded): nothing is presumed for them.
# The database refuses a new version without an answer and any change to the answer.
SQL = """
CREATE FUNCTION documents_version_reading_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.needs_reading IS NULL THEN
      RAISE EXCEPTION 'A new document version records whether people need to read it';
    END IF;
  ELSIF NEW.needs_reading IS DISTINCT FROM OLD.needs_reading THEN
    RAISE EXCEPTION 'Whether people need to read a document version cannot be changed';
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
        migrations.RunSQL(SQL, REVERSE),
    ]
