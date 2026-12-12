"""Browser fields for connected systems. Services remain the authority on changes."""

from django import forms

from core.forms import REASON_HELP, GroupedForm, StyledForm
from core.lookups import LOOKUPS, RemoteSelectMultiple

from . import admin_lookups
from .models import Scope


class ReasonForm(StyledForm, forms.Form):
    reason = forms.CharField(
        max_length=500,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class GrantField(forms.ModelMultipleChoiceField):
    def __init__(self, lookup, **kwargs):
        self.option_label = LOOKUPS[lookup].label
        super().__init__(widget=RemoteSelectMultiple(lookup), required=False, **kwargs)

    def label_from_instance(self, obj):
        return self.option_label(obj)


class PolicyForm(GroupedForm, ReasonForm):
    clients = GrantField(
        "inbound-clients",
        queryset=admin_lookups.clients(),
        label="Client organizations",
    )
    sites = GrantField(
        "inbound-sites",
        queryset=admin_lookups.sites(),
        label="Client sites",
        help_text="Choose specific sites within the selected client organizations.",
    )
    categories = GrantField(
        "inbound-categories",
        queryset=admin_lookups.categories(),
        label="Ticket categories",
        help_text=(
            "Choose categories for ticket searches and links. Restricted categories are excluded."
        ),
    )
    order_categories = GrantField(
        "inbound-categories",
        queryset=admin_lookups.categories(),
        label="Order and pickup categories",
        help_text="Choose from the ticket categories you selected above.",
    )
    order_fields = GrantField(
        "inbound-order-fields",
        queryset=admin_lookups.fields(),
        label="Order and pickup fields",
        help_text="Choose fields from forms in the selected order and pickup categories.",
    )
    allow_person_links = forms.BooleanField(
        label="Allow person links",
        required=False,
        help_text=(
            "Let this system send person links to tickets. Lab Ops masks them and the API "
            "never returns them."
        ),
    )
    snapshot_keys = forms.CharField(
        label="Snapshot keys",
        required=False,
        max_length=838,
        widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}),
        help_text=(
            "Enter one key per line, up to 20 distinct keys of 1 to 40 letters, digits, "
            "hyphens or underscores. Leave blank to accept no snapshot fields."
        ),
    )
    snapshot_days = forms.IntegerField(
        label="Snapshot lifetime",
        min_value=1,
        max_value=30,
        widget=forms.NumberInput(attrs={"unit": "days"}),
        help_text="Days to keep new snapshot values, from 1 to 30.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)

    groups = (
        (
            "Ticket access",
            (
                ("clients", "col-12"),
                ("sites", "col-12"),
                ("categories", "col-12"),
                ("allow_person_links", "col-12"),
            ),
        ),
        ("Supply orders and pickups", (("order_categories", "col-12"), ("order_fields", "col-12"))),
        ("Link snapshots", (("snapshot_keys", "col-12"), ("snapshot_days", "col-12 col-md-6"))),
        ("Change reason", (("reason", "col-12"),)),
    )

    def __init__(self, data=None, *, connection):
        super().__init__(
            data,
            initial={
                "allow_person_links": connection.allow_person_links,
                "snapshot_days": connection.snapshot_days,
                "snapshot_keys": "\n".join(connection.snapshot_keys),
                "expected_revision": connection.revision,
            },
        )
        self.has_ineligible_grants = False
        for name in ("clients", "sites", "categories", "order_categories", "order_fields"):
            selected = list(getattr(connection, name).values_list("pk", flat=True))
            self.initial[name] = selected
            if data is None and self.fields[name].queryset.filter(pk__in=selected).count() < len(
                selected
            ):
                self.has_ineligible_grants = True

    def clean_snapshot_keys(self):
        return [
            line.strip() for line in self.cleaned_data["snapshot_keys"].splitlines() if line.strip()
        ]


class IssueTokenForm(StyledForm, forms.Form):
    scopes = forms.MultipleChoiceField(
        label="Scopes",
        choices=Scope.choices,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Choose only the operations the system needs.",
    )
    expires_at = forms.DateTimeField(
        label="Expires at",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        help_text="Choose a future date and time within 366 days, in the laboratory time zone.",
    )
