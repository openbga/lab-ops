from django.db import migrations

CODENAMES = ("conduct_internal_audits",)


def remove_capabilities(apps, schema_editor):
    """Reversed: the capability goes with its grants, to people and to groups, and their ends, so
    that applying the migration again gives it to nobody. (Django creates the permissions after a
    forward migration and never removes one.)"""
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.filter(
        content_type__app_label="accounts", content_type__model="user", codename__in=CODENAMES
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0014_document_approver_capabilities"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        # The capability that plans and conducts internal audits (accounts.roles.CAPABILITIES,
        # internal_audits.services): a permission Django creates after the migration, granted to
        # nobody.
        migrations.AlterModelOptions(
            name="user",
            options={
                "permissions": [
                    ("view_patient_information", "Can view patient information"),
                    ("review_audit_records", "Can review access and audit records"),
                    ("use_emergency_access", "Can use emergency access"),
                    ("approve_procedures", "Can approve procedures"),
                    ("approve_policies", "Can approve policies"),
                    ("approve_forms", "Can approve forms"),
                    ("approve_external_documents", "Can approve external documents"),
                    ("conduct_internal_audits", "Can conduct internal audits"),
                ],
                "verbose_name": "user",
                "verbose_name_plural": "users",
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, remove_capabilities),
    ]
