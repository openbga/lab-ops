"""Staff notice drafts, confirmations and list filters."""

from django import forms
from django.core.exceptions import ValidationError

from clients.models import Client, ClientSite, OrganizationType
from core.forms import SearchFilter, StyledForm
from core.grids import PAGE_SIZES
from core.lookups import Lookup, RemoteSelectMultiple, register

from . import selectors


def _active_clients():
    return Client.objects.filter(is_active=True)


def _active_sites():
    return ClientSite.objects.filter(is_active=True, client__is_active=True).select_related(
        "client"
    )


def _client_options(request):
    selectors.require_manager(request.user)
    return _active_clients()


def _site_options(request):
    selectors.require_manager(request.user)
    return _active_sites()


register(
    Lookup(
        "notice-clients",
        _client_options,
        ("name", "account_number"),
        ("name", "pk"),
        label=selectors.client_target_label,
    )
)
register(
    Lookup(
        "notice-sites",
        _site_options,
        ("name", "code", "client__name", "client__account_number"),
        ("client__name", "name", "pk"),
        label=selectors.site_target_label,
    )
)


class NoticeClientChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return selectors.client_target_label(obj)


class NoticeSiteChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return selectors.site_target_label(obj)


class NoticeForm(StyledForm, forms.Form):
    title = forms.CharField(max_length=160)
    body = forms.CharField(
        label="Notice text", max_length=5000, widget=forms.Textarea(attrs={"rows": 5})
    )
    starts_on = forms.DateField(
        label="Starts on", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
    )
    ends_on = forms.DateField(
        label="Ends on",
        required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        help_text="Leave blank to keep the notice available until it is withdrawn.",
    )
    requires_acknowledgement = forms.BooleanField(
        label="Request acknowledgement",
        required=False,
        help_text="Ask each recipient to record that they read the notice.",
    )
    client_ids = NoticeClientChoice(
        label="Client organizations",
        queryset=Client.objects.none(),
        required=False,
        widget=RemoteSelectMultiple("notice-clients"),
        help_text="Every active portal account at the selected organizations.",
    )
    site_ids = NoticeSiteChoice(
        label="Sites",
        queryset=ClientSite.objects.none(),
        required=False,
        widget=RemoteSelectMultiple("notice-sites"),
        help_text="Active portal accounts with access that covers a selected site.",
    )
    organization_types = forms.MultipleChoiceField(
        label="Organization types",
        choices=OrganizationType.choices,
        required=False,
        help_text="Every active portal account at organizations of the selected types.",
    )

    def __init__(self, *args, actor, **kwargs):
        selectors.require_manager(actor)
        super().__init__(*args, **kwargs)
        self.initial.setdefault("starts_on", selectors.today())
        self.fields["client_ids"].queryset = _active_clients().order_by("name", "pk")
        self.fields["site_ids"].queryset = _active_sites().order_by("client__name", "name", "pk")

    def clean(self):
        cleaned = super().clean()
        if (
            not self.errors
            and sum(
                bool(cleaned[key])
                for key in (
                    "client_ids",
                    "site_ids",
                    "organization_types",
                )
            )
            != 1
        ):
            raise ValidationError(
                "Select client organizations, sites or organization types using one audience field."
            )
        return cleaned

    def notice_values(self):
        values = self.cleaned_data.copy()
        for name in ("client_ids", "site_ids"):
            values[name] = [row.pk for row in values[name]]
        return values


class PostNoticeForm(forms.Form):
    token = forms.CharField(widget=forms.HiddenInput)


class WithdrawNoticeForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Staff can read this reason in the notice history.",
    )


class NoticeFilterForm(SearchFilter):
    state = forms.ChoiceField(
        label="Status",
        required=False,
        choices=[
            ("", "All statuses"),
            ("Active", "Active"),
            ("Scheduled", "Scheduled"),
            ("Expired", "Expired"),
            ("Withdrawn", "Withdrawn"),
        ],
    )
    per_page = forms.TypedChoiceField(
        required=False,
        choices=[(size, str(size)) for size in PAGE_SIZES],
        coerce=int,
    )


class RecipientFilterForm(SearchFilter):
    acknowledgement = forms.ChoiceField(
        label="Acknowledgement",
        required=False,
        choices=[("", "All recipients"), ("yes", "Acknowledged"), ("no", "Not acknowledged")],
    )
    per_page = forms.TypedChoiceField(
        required=False,
        choices=[(size, str(size)) for size in PAGE_SIZES],
        coerce=int,
    )

    def __init__(self, *args, acknowledgeable, **kwargs):
        super().__init__(*args, **kwargs)
        if not acknowledgeable:
            del self.fields["acknowledgement"]
