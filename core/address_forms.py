"""Country-dependent state and postal controls shared by address forms."""

from django import forms

from .addresses import POSTAL_LENGTH, REGION_LENGTH, US_FORMAT, ZIP_LENGTH
from .vocabulary import US_STATES


class AddressRegion(forms.Widget):
    """Switch controls without changing the field name used by the form and service."""

    template_name = "django/forms/widgets/address_region.html"

    def __init__(self, international):
        super().__init__()
        self.international = international

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        widget = context["widget"]
        state = forms.Select(choices=[("", "Choose a state"), *US_STATES])
        region = forms.TextInput(attrs={"maxlength": REGION_LENGTH})
        widget["state"] = state.get_context(name, value if not self.international else "", attrs)[
            "widget"
        ]
        widget["region"] = region.get_context(name, value if self.international else "", attrs)[
            "widget"
        ]
        widget["international"] = self.international
        return context

    def value_from_datadict(self, data, files, name):
        # Without script a US form also offers a text box for a change of country.
        if self.international and f"{name}_region" in data:
            return data[f"{name}_region"]
        return super().value_from_datadict(data, files, name)


class AddressFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        country = self.fields["country"]
        country.widget.attrs["data-vr-address-country"] = True
        country.help_text = "Leave blank if the country is unknown."
        international = (self["country"].value() or "") not in US_FORMAT
        state = self.fields["state"]
        state.widget = AddressRegion(international)
        state.label = "State, province or region" if international else "State"
        postal = self.fields["postal_code"]
        postal.label = "Postal code" if international else "ZIP code"
        postal.widget.attrs.update(
            {
                "maxlength": POSTAL_LENGTH if international else ZIP_LENGTH,
                "data-vr-postal-length": POSTAL_LENGTH,
                "data-vr-zip-length": ZIP_LENGTH,
            }
        )
