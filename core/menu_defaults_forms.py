"""The staff menu editor. Selected options retain their order on every render."""

from django import forms
from django.utils.translation import gettext_lazy as _

from accounts.roles import ROLES

from .forms import StyledForm
from .menu_defaults import INVALID, destinations


def _favorites(label):
    return forms.MultipleChoiceField(
        label=label, required=False, error_messages={"invalid_choice": INVALID}
    )


class MenuDefaultsForm(StyledForm, forms.Form):
    admin = _favorites(_("Administrator"))
    supervisor = _favorites(_("Supervisor"))
    client_services = _favorites(_("Client services"))
    account_manager = _favorites(_("Account manager"))
    technical = _favorites(_("Technical staff"))
    reason = forms.CharField(
        label=_("Reason"),
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=_(
            "The audit log records the changes and your reason. Leave out patient details."
        ),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for role in ROLES:
            options = destinations(role)
            # Native selects and the searchable picker read selected options in document order.
            keys = dict.fromkeys([*(self[role].value() or []), *options])
            self.fields[role].choices = [(key, options[key]) for key in keys if key in options]
