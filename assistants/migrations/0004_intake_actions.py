from django.db import migrations, models

REVERSE = """
LOCK TABLE assistants_policy, assistants_connection, assistants_actionreceipt
    IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT 1 FROM assistants_policy
        WHERE actions && ARRAY['log_ticket', 'portal_raise_ticket']::varchar[]
    ) OR EXISTS (
        SELECT 1 FROM assistants_connection
        WHERE tools && ARRAY[
            'log_ticket', 'portal_raise_ticket', 'ticket_categories', 'portal_get_service'
        ]::varchar[]
    ) OR EXISTS (
        SELECT 1 FROM assistants_actionreceipt
        WHERE operation IN ('log_ticket', 'portal_raise_ticket')
    ) THEN
        RAISE EXCEPTION 'Cannot remove assistant ticket intake after configuration, approval or use';
    END IF;
END $$;
"""


class Migration(migrations.Migration):
    dependencies = [("assistants", "0003_desk_actions")]

    operations = [
        migrations.AlterField(
            model_name="actionreceipt",
            name="operation",
            field=models.CharField(
                choices=[
                    ("add_internal_note", "Add an internal note"),
                    ("take_ticket", "Take a ticket"),
                    ("portal_reply", "Reply to a ticket you raised"),
                    ("log_ticket", "Log a ticket"),
                    ("portal_raise_ticket", "Raise a ticket from the service menu"),
                ],
                max_length=80,
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE),
    ]
