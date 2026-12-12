from django.db import migrations, models


def refuse_loss(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        cursor.execute("LOCK TABLE links_externalrecordlink IN ACCESS EXCLUSIVE MODE")
    links = apps.get_model("links", "ExternalRecordLink").objects.using(connection.alias)
    if links.exclude(encrypted_person_key="").exists():
        raise RuntimeError("Cannot remove encrypted person keys.")


class Migration(migrations.Migration):
    dependencies = [("links", "0005_ticket_terminology")]

    operations = [
        migrations.AddField(
            model_name="externalrecordlink",
            name="encrypted_person_key",
            field=models.TextField(blank=True, db_default="", default="", editable=False),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_loss),
    ]
