from django.conf import settings
from django.db import migrations, models

# Reading assignments to a laboratory role (documents.reading): an assignment names exactly one of
# a person, a team or a role. The role column has a database default, so an instance of the
# previous release still serving during the upgrade, which does not write it, adds assignments to
# people and teams as before. The guard of migration 0004 now also refuses changing an
# assignment's role.
SQL = """
CREATE OR REPLACE FUNCTION documents_reading_assignment_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Reading assignments cannot be deleted';
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id
     OR NEW.document_id IS DISTINCT FROM OLD.document_id
     OR NEW.person_id IS DISTINCT FROM OLD.person_id
     OR NEW.team_id IS DISTINCT FROM OLD.team_id
     OR NEW.role IS DISTINCT FROM OLD.role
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
"""

# Reversing it would drop the roles that assignments name: refused while any assignment names one.
# Otherwise the guard of migration 0004 comes back as it was.
REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM documents_readingassignment WHERE role <> '') THEN
    RAISE EXCEPTION 'Documents are assigned for reading to roles: migration documents 0005 cannot be reversed';
  END IF;
END
$$;
CREATE OR REPLACE FUNCTION documents_reading_assignment_guard() RETURNS trigger AS $$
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
"""

ROLE_CHOICES = [
    ("admin", "Administrator"),
    ("supervisor", "Supervisor"),
    ("client_services", "Client services"),
    ("account_manager", "Account manager"),
    ("technical", "Technical staff"),
]
ROLES = ("admin", "supervisor", "client_services", "account_manager", "technical")


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0004_reading"),
        ("teams", "0003_ticket_terminology"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="readingassignment",
            name="document_reading_one_target",
        ),
        migrations.AddField(
            model_name="readingassignment",
            name="role",
            field=models.CharField(
                blank=True, choices=ROLE_CHOICES, db_default="", default="", max_length=20
            ),
        ),
        migrations.AddConstraint(
            model_name="readingassignment",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("person__isnull", False), ("role", ""), ("team__isnull", True)),
                    models.Q(("person__isnull", True), ("role", ""), ("team__isnull", False)),
                    models.Q(("person__isnull", True), ("role__in", ROLES), ("team__isnull", True)),
                    _connector="OR",
                ),
                name="document_reading_one_target",
            ),
        ),
        migrations.AddConstraint(
            model_name="readingassignment",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("removed_at__isnull", True), models.Q(("role", ""), _negated=True)
                ),
                fields=("document", "role"),
                name="document_reading_role_once",
                violation_error_message="This role is already assigned.",
            ),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
