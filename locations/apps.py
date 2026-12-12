from django.apps import AppConfig
from django.core.management.color import no_style
from django.db import connections
from django.db.models.signals import post_migrate


class LocationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "locations"
    verbose_name = "Regions and laboratories"

    def ready(self):
        post_migrate.connect(_after_flush, sender=self)


def _after_flush(*, using, apps=None, **kwargs):
    """Django flush clears migration data. Restore the target of the team FK default."""
    if apps is not None:  # migrate uses its historical models and its own data migration
        return
    from .models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory

    _, created = PerformingLaboratory.objects.using(using).get_or_create(
        pk=INITIAL_LABORATORY_ID, defaults=STARTER
    )
    if created:
        db = connections[using]
        with db.cursor() as cursor:
            for sql in db.ops.sequence_reset_sql(no_style(), [PerformingLaboratory]):
                cursor.execute(sql)
