import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

SQL = """
CREATE TRIGGER desk_note_mention_immutable BEFORE UPDATE OR DELETE ON desk_notemention
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION desk_follow_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR
       (NEW.id, NEW.ticket_id, NEW.user_id) IS DISTINCT FROM (OLD.id, OLD.ticket_id, OLD.user_id)
       OR NEW.version <> OLD.version + 1 OR NEW.following = OLD.following THEN
        RAISE EXCEPTION 'A ticket subscription change must advance its version';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER desk_ticket_follow_history BEFORE UPDATE OR DELETE ON desk_ticketfollow
FOR EACH ROW EXECUTE FUNCTION desk_follow_guard();
"""
REVERSE = """
DROP TRIGGER desk_ticket_follow_history ON desk_ticketfollow;
DROP FUNCTION desk_follow_guard();
DROP TRIGGER desk_note_mention_immutable ON desk_notemention;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("desk", "0012_ticket_tags"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TicketFollow",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("following", models.BooleanField()),
                ("version", models.PositiveIntegerField()),
                (
                    "ticket",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="desk.servicerequest",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="ticket_follows",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("ticket", "user"), name="desk_follow_once"),
                ],
            },
        ),
        migrations.CreateModel(
            name="NoteMention",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "entry",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="mentions",
                        to="desk.requestentry",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("entry", "user"), name="desk_mention_once"),
                ],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
