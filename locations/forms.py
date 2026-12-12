from django import forms
from django.conf import settings

from core.address_forms import AddressFormMixin
from core.countries import country_choices
from core.forms import REASON_HELP, GroupedForm, StyledForm

from .models import PerformingLaboratory, Region
from .timezones import zone_choices

CHANGE_RECORD = ("Change record", (("is_active", "col-12"), ("reason", "col-12")))


class LocationForm(GroupedForm, StyledForm, forms.ModelForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["expected_revision"] = self.instance.revision
        else:
            for key in ("expected_revision", "reason", "is_active"):
                self.fields.pop(key)


class RegionForm(LocationForm):
    countries = forms.MultipleChoiceField(
        choices=country_choices,
        required=False,
        help_text="A country can belong to one region. Changes leave existing tickets in place.",
    )
    groups = (
        ("Region", (("name", "col-12"), ("countries", "col-12"))),
        CHANGE_RECORD,
    )

    class Meta:
        model = Region
        fields = ["name", "is_active"]
        help_texts = {
            "is_active": "Before deactivating, remove all countries and take this region off "
            "each laboratory’s list. Earlier tickets keep their region."
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["countries"] = list(
                self.instance.countries.values_list("country", flat=True)
            )


class LaboratoryForm(AddressFormMixin, LocationForm):
    timezone = forms.ChoiceField(label="Time zone", required=False)
    groups = (
        ("Performing laboratory", (("name", "col-md-8"), ("code", "col-md-4"))),
        (
            "Address",
            (
                ("address_line1", "col-md-6"),
                ("address_line2", "col-md-6"),
                ("country", "col-md-6"),
                ("city", "col-md-6"),
                ("state", "col-md-6"),
                ("postal_code", "col-md-6"),
                ("timezone", "col-md-6"),
            ),
        ),
        ("Coverage", (("all_regions", "col-12"), ("regions", "col-12"))),
        CHANGE_RECORD,
    )

    class Meta:
        model = PerformingLaboratory
        fields = [
            "name",
            "code",
            "address_line1",
            "address_line2",
            "country",
            "city",
            "state",
            "postal_code",
            "timezone",
            "all_regions",
            "regions",
            "is_active",
        ]
        help_texts = {
            "regions": "Choose active regions here only if this laboratory serves a limited area.",
            "is_active": "Move or deactivate teams first. Earlier tickets keep this laboratory.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["regions"].queryset = Region.objects.filter(is_active=True)
        self.fields["timezone"].choices = [
            ("", f"Organization ({settings.TIME_ZONE})"),
            *zone_choices(),
        ]
