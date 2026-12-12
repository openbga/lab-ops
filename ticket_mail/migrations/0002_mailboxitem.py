import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ticket_mail", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="mailbox",
            name="polling_mailbox",
            field=models.CharField(blank=True, db_default="", default="", max_length=64),
        ),
        migrations.CreateModel(
            name="MailboxItem",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("key", models.CharField(max_length=64, unique=True)),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="ticket_mail.receipt",
                    ),
                ),
            ],
        ),
        migrations.RunSQL(
            """
            CREATE TRIGGER ticket_mail_mailboxitem_history
            BEFORE UPDATE OR DELETE ON ticket_mail_mailboxitem
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            """,
            """
            LOCK TABLE ticket_mail_mailbox, ticket_mail_mailboxitem IN ACCESS EXCLUSIVE MODE;
            DO $$
            BEGIN
              IF EXISTS (SELECT FROM ticket_mail_mailboxitem)
                 OR EXISTS (SELECT FROM ticket_mail_mailbox WHERE polling_mailbox <> '') THEN
                RAISE EXCEPTION 'Cannot discard ticket mailbox history or settings';
              END IF;
            END $$;
            DROP TRIGGER ticket_mail_mailboxitem_history ON ticket_mail_mailboxitem;
            """,
        ),
    ]
