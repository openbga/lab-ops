"""Performing sites and the laboratory's own country groupings.

The starter has a fixed id so that a migrated team, a ticket and an older writer agree
without a query. It can be renamed and retired like any other laboratory.
"""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import connection, models
from django.db.models import Exists, Q
from django.db.models.functions import Upper

from core.addresses import PostalAddress
from core.countries import country_choices

INITIAL_LABORATORY_ID = 1
STARTER = {"name": "Main laboratory", "code": "MAIN"}
# Setup changes take this exclusively. Intake, corrections and team changes share it.
LOCATIONS_LOCK = (19572, 0)


class Region(models.Model):
    name = models.CharField(max_length=80)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Upper("name"),
                name="region_name_unique",
                violation_error_message="Another region already has this name.",
            )
        ]

    def __str__(self):
        return self.name


class RegionCountry(models.Model):
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name="countries")
    country = models.CharField(max_length=2, choices=country_choices, unique=True)

    class Meta:
        ordering = ["country"]
        constraints = [
            models.CheckConstraint(
                condition=Q(country__regex="^[A-Z]{2}$"), name="region_country_code"
            )
        ]

    def __str__(self):
        return self.get_country_display()


class PerformingLaboratory(PostalAddress):
    name = models.CharField(max_length=160)
    code = models.CharField("Short code", max_length=16)
    timezone = models.CharField("Time zone", max_length=64, blank=True)
    phone = models.CharField(max_length=40, blank=True, default="", db_default="")
    email = models.EmailField(blank=True, default="", db_default="")
    website = models.CharField(
        max_length=200,
        blank=True,
        default="",
        db_default="",
        validators=[URLValidator(schemes=["http", "https"])],
    )
    logo = models.ForeignKey(
        "core.LabLogo", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    all_regions = models.BooleanField("Serve all regions", default=True)
    regions = models.ManyToManyField(
        Region, related_name="laboratories", blank=True, verbose_name="Selected regions"
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Upper("name"),
                name="performing_lab_name_unique",
                violation_error_message="Another laboratory already has this name.",
            ),
            models.UniqueConstraint(
                Upper("code"),
                name="performing_lab_code_unique",
                violation_error_message="Another laboratory already has this short code.",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.timezone:
            try:
                ZoneInfo(self.timezone)
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise ValidationError({"timezone": "Choose a valid time zone."}) from exc

    @property
    def effective_timezone(self):
        return self.timezone or settings.TIME_ZONE


def locations_enabled():
    """One statement. Inactive locations still matter for historical tickets."""
    return PerformingLaboratory.objects.filter(
        ~Q(pk=INITIAL_LABORATORY_ID) | Exists(Region.objects.all())
    ).exists()


def region_for_country(country):
    if not country:
        return None
    return Region.objects.filter(is_active=True, countries__country=country).first()


def hold_locations(*, exclusive=False):
    """Keep a placement and changes to the configuration it reads in commit order."""
    if not connection.in_atomic_block:
        raise RuntimeError("hold_locations() needs a transaction.")
    with connection.cursor() as cursor:
        if exclusive:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(LOCATIONS_LOCK))
        else:
            cursor.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", list(LOCATIONS_LOCK))
