from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from core.change_reasons import reason_field
from core.forms import SearchFilter, StyledForm
from locations.models import PerformingLaboratory
from locations.quality import LaboratoryChoice

from .models import DIGITS, PLACES

VIEWS = (
    ("", _("All items")),
    ("low", _("Low stock")),
    ("empty", _("Out of stock")),
    ("expiring", _("Expires within 30 days")),
    ("expired", _("Expired stock")),
)


class ItemFilter(SearchFilter):
    laboratory = LaboratoryChoice(
        label=_("Performing laboratory"),
        queryset=PerformingLaboratory.objects.all(),
        empty_label=_("All laboratories"),
        required=False,
    )
    show = forms.ChoiceField(label=_("Show"), choices=VIEWS, required=False)


def amount(label, *, minimum=Decimal("0.0001"), **kwargs):
    return forms.DecimalField(
        label=label,
        max_digits=DIGITS,
        decimal_places=PLACES,
        min_value=minimum,
        widget=forms.NumberInput(attrs={"inputmode": "decimal"}),
        **kwargs,
    )


class ItemDetails(StyledForm, forms.Form):
    name = forms.CharField(label=_("Name"), max_length=160)
    minimum = amount(
        _("Minimum"),
        minimum=0,
        required=False,
        help_text=_("Low stock starts at or below this quantity."),
    )


class ItemForm(ItemDetails):
    field_order = ("laboratory", "code", "name", "unit", "minimum")
    laboratory = LaboratoryChoice(
        label=_("Performing laboratory"),
        queryset=PerformingLaboratory.objects.filter(is_active=True),
        empty_label=_("Choose a laboratory"),
    )
    code = forms.CharField(label=_("Item code"), max_length=64)
    unit = forms.CharField(label=_("Unit"), max_length=60)


class LotDetails(StyledForm, forms.Form):
    location = forms.CharField(label=_("Storage location"), max_length=160)
    expires_on = forms.DateField(
        label=_("Expiry date"), required=False, widget=forms.DateInput(attrs={"type": "date"})
    )


class LotForm(LotDetails):
    field_order = ("number", "location", "expires_on", "quantity")
    number = forms.CharField(label=_("Lot number"), max_length=64)
    quantity = amount(_("Quantity"))


class RevisionForm(forms.Form):
    kept_revision = "revision"
    revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class EditItemForm(RevisionForm, ItemDetails):
    reason = reason_field(label=_("Reason"), max_length=1000, help_text="")


class EditLotForm(RevisionForm, LotDetails):
    reason = reason_field(label=_("Reason"), max_length=1000, help_text="")


class MovementForm(StyledForm, RevisionForm):
    quantity = amount(_("Quantity"))
    reason = reason_field(label=_("Reason"), max_length=1000, required=False, help_text="")


class RecountForm(MovementForm):
    quantity = amount(
        _("Quantity"), minimum=0, help_text=_("Enter the full count, including any expired stock.")
    )
    reason = reason_field(label=_("Reason"), max_length=1000, help_text="")
