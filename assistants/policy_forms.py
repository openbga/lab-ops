"""Admin-only forms. Confirmation fields stay out of the values sent to the service."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from accounts.roles import ROLE_LABELS
from core.forms import StyledForm

from .models import OPTIONAL_CLASSES, DeskAction, Group


class Lines(forms.CharField):
    """One host or callback per line. Keep the original input on validation errors."""

    def __init__(self, **kwargs):
        super().__init__(widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}), **kwargs)

    def prepare_value(self, value):
        return "\n".join(value) if isinstance(value, list) else value

    def clean(self, value):
        lines = super().clean(value).splitlines()
        return [line.strip() for line in lines if line.strip()]


def _choices(label, choices, help_text):
    return forms.MultipleChoiceField(
        label=label,
        choices=choices,
        required=False,
        help_text=help_text,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )


class Sections:
    # "groups" is one of the editable settings, so use a distinct name for form sections.
    def grouped(self):
        return [(legend, [self[name] for name in names]) for legend, names in self.sections]


class ChangeForm(ConfirmIdentity, StyledForm, Sections, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Kept with the change in History. Leave out patient information and credentials.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)


class PolicyForm(ChangeForm):
    is_enabled = forms.BooleanField(
        label="Enable assistant access",
        required=False,
        help_text=(
            "Turning this off ends every connection. Turning it back on requires new approvals."
        ),
    )
    roles = _choices(
        "Staff roles",
        ROLE_LABELS.items(),
        "Staff must hold a selected role directly. Administrators also need a selected role.",
    )
    allow_portal = forms.BooleanField(
        label="Allow portal accounts",
        required=False,
        help_text=(
            "Only accounts with current portal access can connect. They cannot share patient "
            "information."
        ),
    )
    metadata_hosts = Lines(
        label="Metadata hosts",
        required=False,
        help_text=(
            "One exact public host per line, such as assistant.example. Only list hosts you "
            "trust to name assistants and return addresses. Removing a host ends its metadata "
            "connections."
        ),
    )
    lifetime_days = forms.IntegerField(
        label="Maximum lifetime",
        min_value=1,
        max_value=90,
        help_text="From approval, 1 to 90 days.",
        widget=forms.NumberInput(attrs={"unit": "days"}),
    )
    idle_days = forms.IntegerField(
        label="End after inactivity",
        min_value=1,
        max_value=30,
        help_text="From last use or approval, 1 to 30 days.",
        widget=forms.NumberInput(attrs={"unit": "days"}),
    )
    calls_per_minute = forms.IntegerField(
        label="Calls per minute",
        min_value=1,
        max_value=2147483647,
        help_text="A separate limit for each connection.",
    )
    groups = _choices(
        "Look-up groups",
        Group.choices,
        "Each group includes record facts. The person's permissions and the laboratory's "
        "module settings still apply. Clearing Tickets also clears all ticket actions.",
    )
    classes = _choices(
        "Additional fields",
        [(item.value, item.label) for item in OPTIONAL_CLASSES],
        "Text, dates and external links can identify patients even without a patient mark. "
        "Only enable look-ups and fields you know carry no patient information.",
    )
    actions = _choices(
        "Ticket actions",
        DeskAction.choices,
        "Select Tickets under Look-up groups first. Staff can add notes, take tickets or log "
        "tickets for clients. Portal accounts can reply to their own tickets or raise tickets "
        "from the service menu. Each action needs separate approval, which covers any look-ups "
        "listed with it. Clearing an action ends every connection approved for it.",
    )
    sections = (
        ("Who can connect", ["is_enabled", "roles", "allow_portal", "metadata_hosts"]),
        ("Connection limits", ["lifetime_days", "idle_days", "calls_per_minute"]),
        ("What assistants can read", ["groups", "classes"]),
        ("What assistants can change", ["actions"]),
        ("Reason for the change", ["reason"]),
    )


class ClientForm(ChangeForm):
    name = forms.CharField(
        label="Assistant name",
        max_length=120,
        help_text="Shown when a person approves a connection. Renaming ends existing connections.",
    )
    client_id = forms.CharField(
        label="Client ID",
        max_length=512,
        help_text=(
            "The exact public identifier from the assistant. You cannot change it later. Never "
            "enter a secret."
        ),
    )
    redirect_uris = Lines(
        label="Return addresses",
        help_text=(
            "One exact HTTPS address per line. A local application can use an HTTP loopback IP "
            "address with a fixed port. Removing an address ends its connections."
        ),
    )
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text=(
            "This registration replaces metadata for this client ID. Clearing Active blocks it "
            "and ends its connections."
        ),
    )
    agreement = forms.CharField(
        label="Agreement statement",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=(
            "State that the laboratory has a written agreement covering patient information "
            "sent to the service behind this assistant. We record your statement, name and "
            "date. The laboratory decides whether the agreement covers this use."
        ),
    )
    allow_patient = forms.BooleanField(
        label="Allow patient information",
        required=False,
        help_text=(
            "Requires Active and an agreement statement for this client ID. Staff also need the"
            " patient capability and must approve this separately. Withdrawing permission or "
            "changing the statement ends patient connections."
        ),
    )
    sections = (
        ("Registration", ["name", "client_id", "redirect_uris", "is_active"]),
        ("Patient information", ["agreement", "allow_patient"]),
        ("Reason for the change", ["reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client_id"].disabled = bool(self.initial.get("client_id"))
