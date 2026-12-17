from django import forms
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.address_forms import AddressFormMixin
from core.countries import COUNTRIES
from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders
from core.vocabulary import US_STATES
from core.widgets import ListOrOtherField, TelInput
from region_access.clients import client_readers, staff_clients
from region_access.models import region_access_enabled
from region_access.scope import region_grants

from .account_filters import AccountOwnerFilter
from .models import Client, ClientContact, ClientSite, OrganizationType, Responsibility

# Suggestions only: the role is free text, and "Other" takes any wording the laboratory uses.
CONTACT_ROLES = (
    "Primary contact",
    "Billing",
    "Results and reports",
    "Ordering and requisitions",
    "Technical or quality",
)


class ParentField(forms.ModelChoiceField):
    def __init__(self, **kwargs):
        super().__init__(
            queryset=Client.objects.none(),
            required=False,
            empty_label="No parent organization",
            widget=RemoteSelect("clients"),
            label="Parent organization",
            help_text="The health system, utility or sponsor this organization belongs to, if any.",
            **kwargs,
        )


class ClientForm(AddressFormMixin, GroupedForm, StyledForm, forms.ModelForm):
    parent = ParentField()
    account_owner = StaffChoiceField(
        queryset=role_holders().order_by("first_name", "last_name", "username"),
        widget=RemoteSelect("role-holders"),
        required=False,
        empty_label="No account owner",
        label="Account owner",
        help_text="The laboratory staff member who looks after the relationship.",
    )

    groups = (
        (
            "Organization",
            (
                ("name", "col-md-8"),
                ("account_number", "col-md-4"),
                ("organization_type", "col-md-6"),
                ("parent", "col-md-6"),
                ("account_owner", "col-md-6"),
            ),
        ),
        ("Reaching the organization", (("email", "col-md-7"), ("phone", "col-md-5"))),
        (
            "Mailing address",
            (
                ("address_line1", "col-md-7"),
                ("address_line2", "col-md-5"),
                ("country", "col-md-6"),
                ("city", "col-md-6"),
                ("state", "col-md-6"),
                ("postal_code", "col-md-6"),
            ),
        ),
        ("Portal approvals", (("allow_self_approval", "col-12"),)),
        ("Notes", (("notes", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is None:
            return
        clients = staff_clients(user).exclude(pk=self.instance.pk)
        if self.instance.parent_id:
            # An existing parent may still be named and kept after leaving scope.
            clients = clients | Client.objects.filter(pk=self.instance.parent_id)
        self.fields["parent"].queryset = clients
        if not region_access_enabled():
            return
        if not self.instance.pk and not region_grants(user).filter(region=None).exists():
            self.fields["country"].required = True
            self.fields["country"].help_text = "Choose a country in one of your regions."
        owner = self.fields["account_owner"]
        owner.help_text = (
            "Choose Country first. Only staff who can open the organization are offered."
        )
        owner.widget.attrs["data-vr-owner-for"] = self.instance.pk or "new"
        owner.queryset = owner.queryset.filter(
            client_readers(self.instance.pk, self["country"].value() or "")
        )

    class Meta:
        model = Client
        fields = [
            "name",
            "account_number",
            "organization_type",
            "parent",
            "account_owner",
            "email",
            "phone",
            "address_line1",
            "address_line2",
            "country",
            "city",
            "state",
            "postal_code",
            "notes",
            "allow_self_approval",
        ]
        labels = {
            "name": "Organization name",
            "notes": "Internal notes",
            "organization_type": "Organization type",
            "allow_self_approval": "Allow portal approvers to decide tickets they raised",
        }
        help_texts = {
            "allow_self_approval": "Applies only to accounts with approval access for the ticket. "
            "Leave clear to require another approver."
        }
        widgets = {"notes": forms.Textarea(attrs={"rows": 3}), "phone": TelInput()}


class ClientEditForm(ClientForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        owner_id = self.instance.account_owner_id
        if owner_id is not None:
            # The current owner stays shown and chosen after leaving, so saving other details
            # keeps them; a new owner must still be active staff (the lookup offers no other,
            # and the service checks one that is set or changed).
            field = self.fields["account_owner"]
            field.queryset = field.queryset.model.objects.filter(
                models.Q(pk__in=field.queryset.values("pk")) | models.Q(pk=owner_id)
            ).order_by("first_name", "last_name", "username")
            name = field.label_from_instance
            field.label_from_instance = lambda user: (
                name(user) if user.is_active else f"{name(user)}, inactive"
            )

    class Meta(ClientForm.Meta):
        fields = [*ClientForm.Meta.fields, "is_active"]
        labels = {**ClientForm.Meta.labels, "is_active": "Active"}
        help_texts = {
            **ClientForm.Meta.help_texts,
            "is_active": "Clear to stop working with this organization. Its records and history "
            "stay readable, and its portal accounts keep their own Active setting.",
        }


class SiteChoices(forms.ModelMultipleChoiceField):
    """Sites of one organization as checkboxes: its active sites plus any already chosen."""

    def __init__(self, **kwargs):
        kwargs.setdefault("queryset", ClientSite.objects.none())
        kwargs.setdefault("required", False)
        kwargs.setdefault(
            "widget", forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"})
        )
        super().__init__(**kwargs)

    def limit_to(self, client, chosen=()):
        self.queryset = ClientSite.objects.filter(
            models.Q(client=client) & (models.Q(is_active=True) | models.Q(pk__in=chosen))
        ).order_by("name", "pk")

    def label_from_instance(self, site):
        label = f"{site.name} ({site.code})" if site.code else site.name
        return label if site.is_active else f"{label}, inactive"


class ContactForm(StyledForm, forms.ModelForm):
    role = ListOrOtherField(
        CONTACT_ROLES,
        max_length=80,
        required=False,
        help_text="What the laboratory contacts this person about.",
    )
    responsibilities = forms.MultipleChoiceField(
        choices=Responsibility.choices,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="What this person deals with. Responsibilities route work; they do not "
        "record authority to receive results.",
    )
    sites = SiteChoices(
        label="Sites served",
        help_text="Leave all clear when the contact serves the whole organization.",
    )

    class Meta:
        model = ClientContact
        fields = ["name", "role", "email", "phone", "responsibilities"]
        widgets = {"phone": TelInput()}

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        chosen = list(self.instance.sites.values_list("pk", flat=True)) if self.instance.pk else []
        self.fields["sites"].limit_to(client, chosen)
        if self.instance.pk and not self.is_bound:
            self.initial["sites"] = chosen
        # A choice posted from a form drawn while a site was still offered stays, so that it is
        # refused as no longer valid rather than dropped (which would mean the whole organization).
        if not self.fields["sites"].queryset.exists() and not self._posted("sites"):
            del self.fields["sites"]

    def _posted(self, name):
        if not self.is_bound:
            return False
        key = self.add_prefix(name)
        values = self.data.getlist(key) if hasattr(self.data, "getlist") else self.data.get(key)
        return bool(values)


class ContactEditForm(ContactForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )

    class Meta(ContactForm.Meta):
        fields = [*ContactForm.Meta.fields, "is_active"]
        labels = {"is_active": "Active"}


class SiteForm(AddressFormMixin, GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            "Site",
            (("name", "col-md-6"), ("code", "col-md-3"), ("kind", "col-md-3")),
        ),
        (
            "Address and phone",
            (
                ("address_line1", "col-md-7"),
                ("address_line2", "col-md-5"),
                ("country", "col-md-6"),
                ("city", "col-md-6"),
                ("state", "col-md-6"),
                ("postal_code", "col-md-6"),
                ("phone", "col-md-5"),
            ),
        ),
        ("Instructions", (("instructions", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = ClientSite
        fields = [
            "name",
            "code",
            "kind",
            "address_line1",
            "address_line2",
            "country",
            "city",
            "state",
            "postal_code",
            "phone",
            "instructions",
        ]
        labels = {"name": "Site name", "instructions": "Internal instructions"}
        widgets = {
            "phone": TelInput(),
            "instructions": forms.Textarea(attrs={"rows": 3}),
            "code": forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        }
        help_texts = {
            "instructions": "For laboratory staff: access, opening hours, where to leave kits. "
            "Not shown to the client.",
        }


class SiteEditForm(SiteForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )

    class Meta(SiteForm.Meta):
        fields = [*SiteForm.Meta.fields, "is_active"]
        labels = {**SiteForm.Meta.labels, "is_active": "Active"}
        help_texts = {
            **SiteForm.Meta.help_texts,
            "is_active": "Clear when the organization no longer works from this site. Its "
            "tickets and history are kept; it is no longer offered for new tickets.",
        }


class ClientFilter(AccountOwnerFilter, ActiveFilter):
    portal_before = forms.DateField(
        label="Portal access ending before",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    region = forms.ChoiceField(
        required=False,
        choices=[("", "Any region"), ("none", "No region")],
        label="Region",
    )
    organization_type = forms.ChoiceField(
        required=False,
        choices=[("", "Any type"), *OrganizationType.choices],
        label="Organization type",
    )
    country = forms.ChoiceField(required=False, choices=[("", "Any country"), *COUNTRIES])
    state = forms.ChoiceField(required=False, choices=[("", "Any state"), *US_STATES])
    contacts = forms.ChoiceField(
        required=False,
        choices=[("", "Any contacts"), ("none", _("No active contact"))],
        label="Contacts",
    )


SCOPE_CHOICES = (
    ("organization", "The whole organization"),
    ("sites", "Listed sites only"),
)


class ApprovalSites(SiteChoices):
    def label_from_instance(self, site):
        return f"Approve for {super().label_from_instance(site)}"


class PortalAccessForm(StyledForm, forms.Form):
    """Linked contact, scope and last day of one portal account
    (clients.services.set_portal_access, which refuses a new last day in the past)."""

    contact = forms.ModelChoiceField(
        queryset=ClientContact.objects.none(),
        required=False,
        empty_label="No linked contact",
        label="Linked contact",
        help_text="The contact this account belongs to. The account is told about tickets "
        "raised for this contact when it can see them.",
    )
    scope = forms.ChoiceField(
        choices=SCOPE_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        label="Tickets this account sees",
        help_text="Besides these, an account always sees the tickets it raised itself.",
    )
    sites = SiteChoices(
        label="Listed sites",
        help_text="With Listed sites only: the sites whose tickets this account sees.",
    )
    approve_organization = forms.BooleanField(
        required=False,
        label="Approve tickets for the whole organization",
        help_text="Requires access to the whole organization. Leave clear for site approvals.",
    )
    approval_sites = ApprovalSites(
        label="Approval sites",
        help_text="Choose active sites whose tickets this account sees. Leave both approval "
        "options clear to give no approval access.",
    )
    last_day = forms.DateField(
        required=False,
        label="Last day of this access (optional)",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="After this day ends, in the laboratory's time zone, the account sees only the "
        "tickets it raised itself until its access is set again. Leave empty for no end.",
    )
    # The last day as the page showed it (clients.services.set_portal_access: a day sent back
    # unchanged keeps the end as stored).
    shown_last_day = forms.DateField(widget=forms.HiddenInput, required=False)
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, account, access=None, **kwargs):
        super().__init__(*args, **kwargs)
        contacts = ClientContact.objects.filter(client_id=account.client_id)
        current = access.contact_id if access and access.client_id == account.client_id else None
        self.fields["contact"].queryset = contacts.filter(
            models.Q(is_active=True) | models.Q(pk=current)
        ).order_by("name", "pk")
        self.fields["contact"].label_from_instance = lambda contact: contact.name
        chosen = (
            list(access.sites.filter(client_id=account.client_id).values_list("pk", flat=True))
            if access
            else []
        )
        self.fields["sites"].limit_to(account.client, chosen)
        applies = access and access.applies_to(account)
        approvals = (
            list(
                access.approval_sites.filter(client_id=account.client_id).values_list(
                    "pk", flat=True
                )
            )
            if applies
            else []
        )
        self.fields["approval_sites"].limit_to(account.client, approvals)
        if not self.is_bound:
            self.initial.setdefault("sites", chosen)
            self.initial.setdefault(
                "approve_organization", bool(applies and access.approve_organization)
            )
            self.initial.setdefault("approval_sites", approvals)
        if access is not None:
            self.fields["expected_revision"].required = True  # editing a grant: never blind
            self.fields["reason"] = forms.CharField(
                label="Reason for change",
                help_text=REASON_HELP,
                widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
            )

    def clean(self):
        data = super().clean()
        data["whole_organization"] = data.get("scope") == "organization"
        if data["whole_organization"]:
            data["sites"] = []
        elif "scope" in data and not data.get("sites"):
            self.add_error("sites", "Choose at least one site, or the whole organization.")
        if data.get("approve_organization"):
            if not data["whole_organization"]:
                self.add_error(
                    "approve_organization", "Choose access to the whole organization first."
                )
            if data.get("approval_sites"):
                self.add_error(
                    "approval_sites", "Clear the sites to approve for the whole organization."
                )
        return data


class TimelineFilter(StyledForm, forms.Form):
    """Filters of the per-client timeline (clients.timeline)."""

    kind = forms.ChoiceField(required=False, label="Kind")
    site = forms.ModelChoiceField(
        queryset=ClientSite.objects.none(), required=False, empty_label="All sites"
    )

    def __init__(self, *args, client, **kwargs):
        from .timeline import KINDS

        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [("", "All kinds"), *KINDS]
        self.fields["site"].queryset = client.sites.order_by("-is_active", "name", "pk")
