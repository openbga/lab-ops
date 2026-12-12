import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("client_notices", "0001_initial"),
        ("jobs", "0003_signature_check_state"),
    ]

    operations = [
        migrations.CreateModel(
            name="Delivery",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                (
                    "message",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="jobs.notice",
                    ),
                ),
                (
                    "recipient",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT, to="client_notices.recipient"
                    ),
                ),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(
            """
            CREATE TRIGGER client_notice_delivery_immutable
            BEFORE UPDATE OR DELETE ON client_notices_delivery
            FOR EACH ROW EXECUTE FUNCTION client_notices_append_only();
            """,
            """
            LOCK TABLE client_notices_delivery IN ACCESS EXCLUSIVE MODE;
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM client_notices_delivery) THEN
                    RAISE EXCEPTION 'Cannot remove recorded client notice deliveries';
                END IF;
            END $$;
            DROP TRIGGER client_notice_delivery_immutable ON client_notices_delivery;
            """,
        ),
    ]
