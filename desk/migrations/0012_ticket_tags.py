from django.conf import settings
from django.db import migrations, models
from django.db.models.functions import Trim, Upper

SQL = """
CREATE FUNCTION desk_ticket_tag_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.retired_at IS NOT NULL THEN
        RAISE EXCEPTION 'Ticket tags cannot be deleted or changed after retirement';
    END IF;
    IF NEW.id <> OLD.id OR NEW.revision <> OLD.revision + 1 THEN
        RAISE EXCEPTION 'A ticket tag change requires the next revision';
    END IF;
    IF NEW.retired_at IS NOT NULL AND NEW.name IS DISTINCT FROM OLD.name THEN
        RAISE EXCEPTION 'Retirement must preserve the ticket tag name';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER desk_ticket_tag_history BEFORE UPDATE OR DELETE ON desk_tickettag
FOR EACH ROW EXECUTE FUNCTION desk_ticket_tag_guard();
"""
REVERSE = """
DROP TRIGGER desk_ticket_tag_history ON desk_tickettag;
DROP FUNCTION desk_ticket_tag_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("desk", "0011_reply_templates"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TicketTag",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=80)),
                ("revision", models.PositiveIntegerField(default=1)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("retired_at", models.DateTimeField(blank=True, null=True)),
                (
                    "updated_by",
                    models.ForeignKey(
                        on_delete=models.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL
                    ),
                ),
            ],
            options={
                "ordering": ["name", "pk"],
                "constraints": [
                    models.UniqueConstraint(
                        Upper(Trim("name")),
                        name="desk_ticket_tag_name",
                        violation_error_message="A ticket tag already has this name, including retired tags.",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="TicketTagAssignment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("added_at", models.DateTimeField(auto_now_add=True)),
                (
                    "added_by",
                    models.ForeignKey(
                        on_delete=models.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL
                    ),
                ),
                (
                    "tag",
                    models.ForeignKey(
                        on_delete=models.PROTECT, related_name="assignments", to="desk.tickettag"
                    ),
                ),
                (
                    "ticket",
                    models.ForeignKey(
                        on_delete=models.PROTECT,
                        related_name="tag_assignments",
                        to="desk.servicerequest",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=["ticket", "tag"], name="desk_ticket_tag_once")
                ]
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
