import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# Reading assignments and reading requests (documents.reading). The database keeps both as history:
# an assignment is never deleted and changes only once, when it is removed with who, when and why;
# a request is never deleted, is asked only for a version given an effective date and not before
# that day, and changes only once, when its person acknowledges it with a sign-off that means
# Acknowledged, signed by that person for that request and that version, at the moment recorded.
SQL = """
CREATE FUNCTION documents_reading_assignment_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Reading assignments cannot be deleted';
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id
     OR NEW.document_id IS DISTINCT FROM OLD.document_id
     OR NEW.person_id IS DISTINCT FROM OLD.person_id
     OR NEW.team_id IS DISTINCT FROM OLD.team_id
     OR NEW.added_by_id IS DISTINCT FROM OLD.added_by_id
     OR NEW.added_at IS DISTINCT FROM OLD.added_at THEN
    RAISE EXCEPTION 'A reading assignment cannot be changed, only removed';
  END IF;
  IF OLD.removed_at IS NOT NULL AND (
       NEW.removed_at IS DISTINCT FROM OLD.removed_at
       OR NEW.removed_by_id IS DISTINCT FROM OLD.removed_by_id
       OR NEW.removal_reason IS DISTINCT FROM OLD.removal_reason) THEN
    RAISE EXCEPTION 'A removed reading assignment cannot be changed';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_reading_assignment_guard BEFORE UPDATE OR DELETE
ON documents_readingassignment FOR EACH ROW EXECUTE FUNCTION documents_reading_assignment_guard();

CREATE FUNCTION documents_reading_request_guard() RETURNS trigger AS $$
DECLARE
  effective date;
  signer bigint;
  meaning text;
  record_type text;
  record_id bigint;
  signed_at timestamptz;
  signed_version text;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Reading requests cannot be deleted';
  END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT v.effective_from INTO effective FROM documents_version v WHERE v.id = NEW.version_id;
    IF effective IS NULL OR NEW.asked_on < effective THEN
      RAISE EXCEPTION 'A reading request is asked for a version from the day it takes effect';
    END IF;
    IF NEW.sign_off_id IS NOT NULL OR NEW.acknowledged_at IS NOT NULL THEN
      RAISE EXCEPTION 'A reading request is acknowledged after it is asked';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id
     OR NEW.version_id IS DISTINCT FROM OLD.version_id
     OR NEW.person_id IS DISTINCT FROM OLD.person_id
     OR NEW.asked_on IS DISTINCT FROM OLD.asked_on
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'A reading request cannot be changed';
  END IF;
  IF OLD.sign_off_id IS NOT NULL THEN
    IF NEW.sign_off_id IS DISTINCT FROM OLD.sign_off_id
       OR NEW.acknowledged_at IS DISTINCT FROM OLD.acknowledged_at THEN
      RAISE EXCEPTION 'An acknowledgement cannot be changed';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.sign_off_id IS NOT NULL THEN
    SELECT s.signed_by_id, s.meaning, s.record_type, s.record_id, s.signed_at,
           s.content::json -> 'record' -> 'version' ->> 'id'
      INTO signer, meaning, record_type, record_id, signed_at, signed_version
      FROM core_signoff s WHERE s.id = NEW.sign_off_id;
    IF signer IS DISTINCT FROM NEW.person_id
       OR meaning IS DISTINCT FROM 'acknowledged'
       OR record_type IS DISTINCT FROM 'documents.reading'
       OR record_id IS DISTINCT FROM NEW.id
       OR signed_version IS DISTINCT FROM NEW.version_id::text
       OR NEW.acknowledged_at IS DISTINCT FROM signed_at THEN
      RAISE EXCEPTION 'A reading request is acknowledged by its person, signed as acknowledged for it and its version';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_reading_request_guard BEFORE INSERT OR UPDATE OR DELETE
ON documents_readingrequest FOR EACH ROW EXECUTE FUNCTION documents_reading_request_guard();
"""
# Reversing it would drop the assignments and requests: refused while any exists.
REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM documents_readingassignment)
     OR EXISTS (SELECT 1 FROM documents_readingrequest) THEN
    RAISE EXCEPTION 'Documents are assigned for reading: migration documents 0004 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER document_reading_request_guard ON documents_readingrequest;
DROP FUNCTION documents_reading_request_guard();
DROP TRIGGER document_reading_assignment_guard ON documents_readingassignment;
DROP FUNCTION documents_reading_assignment_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0012_signoff_and_director"),
        ("documents", "0003_version_needs_reading"),
        ("teams", "0003_ticket_terminology"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReadingAssignment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("added_at", models.DateTimeField(auto_now_add=True)),
                ("removed_at", models.DateTimeField(blank=True, null=True)),
                ("removal_reason", models.TextField(blank=True, max_length=2000)),
                (
                    "added_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "document",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reading_assignments",
                        to="documents.document",
                    ),
                ),
                (
                    "person",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "removed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "team",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="teams.team",
                    ),
                ),
            ],
            options={
                "verbose_name": "reading assignment",
                "ordering": ["document", "pk"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("person__isnull", False), ("team__isnull", True)),
                            models.Q(("person__isnull", True), ("team__isnull", False)),
                            _connector="OR",
                        ),
                        name="document_reading_one_target",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("removal_reason", ""),
                                ("removed_at__isnull", True),
                                ("removed_by__isnull", True),
                            ),
                            models.Q(
                                (
                                    "removal_reason__regex",
                                    r"[^\t\n\v\f\r\x1c-\x1f \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]",
                                ),
                                ("removed_at__isnull", False),
                                ("removed_by__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="document_reading_removal_complete",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("person__isnull", False), ("removed_at__isnull", True)),
                        fields=("document", "person"),
                        name="document_reading_person_once",
                        violation_error_message="This person is already assigned.",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("removed_at__isnull", True), ("team__isnull", False)),
                        fields=("document", "team"),
                        name="document_reading_team_once",
                        violation_error_message="This team is already assigned.",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ReadingRequest",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("asked_on", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("acknowledged_at", models.DateTimeField(blank=True, null=True)),
                (
                    "person",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "sign_off",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.signoff",
                    ),
                ),
                (
                    "version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reading_requests",
                        to="documents.version",
                    ),
                ),
            ],
            options={
                "verbose_name": "reading request",
                "ordering": ["version", "pk"],
                "indexes": [
                    models.Index(fields=["person", "version"], name="document_reading_person")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("version", "person"), name="document_reading_request_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("acknowledged_at__isnull", True), ("sign_off__isnull", True)),
                            models.Q(
                                ("acknowledged_at__isnull", False), ("sign_off__isnull", False)
                            ),
                            _connector="OR",
                        ),
                        name="document_reading_request_signed",
                    ),
                ],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
