from django.db import migrations, models

REVERSE = """
LOCK TABLE request_forms_catalog_clients IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM request_forms_catalog_clients) THEN
    RAISE EXCEPTION 'Catalogs have named organizations. Migration request_forms 0008 cannot be reversed';
  END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("clients", "0010_client_approvals"),
        ("request_forms", "0007_organization_types"),
    ]

    operations = [
        migrations.AddField(
            model_name="catalog",
            name="clients",
            field=models.ManyToManyField(
                blank=True,
                help_text="Leave empty to offer this catalog to every client organization.",
                related_name="request_catalogs",
                to="clients.client",
                verbose_name="client organizations",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE),
    ]
