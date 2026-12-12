from django.db import migrations, models


def activate(apps, schema_editor):
    from core import protection
    from core.encryption_maintenance import convert

    if protection.enabled():
        convert(apps, schema_editor.connection)


def refuse_loss(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("LOCK TABLE core_dataencryptionstate IN ACCESS EXCLUSIVE MODE")
        cursor.execute("SELECT 1 FROM core_dataencryptionstate LIMIT 1")
        if cursor.fetchone():
            raise RuntimeError("Cannot reverse field encryption after activation.")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0019_change_reasons"),
        ("mfa", "0003_authenticator_type_uniq"),
        ("sessions", "0001_initial"),
        ("links", "0006_person_key"),
        ("request_forms", "0004_protect_answers"),
    ]

    operations = [
        migrations.CreateModel(
            name="DataEncryptionState",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("check_value", models.TextField(editable=False)),
                ("activated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("pk", 1)), name="data_encryption_singleton"
                    )
                ],
            },
        ),
        migrations.RunPython(activate, refuse_loss),
    ]
