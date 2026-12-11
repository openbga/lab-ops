"""Mailing addresses shared by the profile, organizations, sites and laboratories."""

from django.core.exceptions import ValidationError
from django.db import models

from .countries import country_choices
from .vocabulary import US_STATES

US_FORMAT = ("", "US")  # Blank keeps the original controls without assigning a country.
US_CODES = frozenset(dict(US_STATES))
REGION_LENGTH = 80
POSTAL_LENGTH = 32
ZIP_LENGTH = 12


class PostalAddress(models.Model):
    address_line1 = models.CharField("Street address", max_length=160, blank=True)
    address_line2 = models.CharField("Suite, building or PO box", max_length=160, blank=True)
    country = models.CharField(
        max_length=2, choices=country_choices, blank=True, default="", db_default=""
    )
    city = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=REGION_LENGTH, blank=True)
    postal_code = models.CharField("ZIP code", max_length=POSTAL_LENGTH, blank=True)

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        if self.country in US_FORMAT:
            errors = {}
            if self.state and self.state not in US_CODES:
                errors["state"] = "Choose a US state or territory, or select another country."
            if self.postal_code and len(self.postal_code) > ZIP_LENGTH:
                errors["postal_code"] = f"Enter a ZIP code of at most {ZIP_LENGTH} characters."
            if errors:
                raise ValidationError(errors)

    @property
    def address_lines(self):
        """Show only the parts recorded, even for a country on its own."""
        locality = " ".join(
            part
            for part in (
                f"{self.city}," if self.city and self.state else self.city,
                self.state,
                self.postal_code,
            )
            if part
        )
        lines = (self.address_line1, self.address_line2, locality, self.get_country_display())
        return [line for line in lines if line]
