"""Service risk registration and review, with authorized staff and CAPA choices."""

from django import forms
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from core.change_reasons import reason_field
from core.forms import SearchFilter, StyledForm
from core.ids import whole_number
from core.lookups import Lookup, RemoteSelect, register, role_holders, staff_label
from core.modules import require_enabled

from . import risks, services
from .forms import RevisionForm, TextAreaField


def _owners(request):
    require_enabled(services.MODULE)
    risks.require_supervisor(risks.current_staff(request.user))
    return role_holders()


def _capas(request):
    if "risk" in request.GET:
        risk = get_object_or_404(
            risks.staff_risks(request.user),
            pk=whole_number(request.GET["risk"]),
            review_on__isnull=False,
        )
        if not risks.can_review(request.user, risk):
            raise PermissionDenied(risks.REVIEW_REFUSAL)
    else:
        _owners(request)
    return risks.preventive_capas(request.user)


def _capa_label(capa):
    return f"{capa.number} · {capa.title}"


register(
    Lookup(
        "risk-owners",
        _owners,
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)
register(Lookup("risk-capas", _capas, ("number", "title"), ("-pk",), label=_capa_label))


class RiskFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[("", "Any status"), ("active", "Active"), ("retired", "Retired")],
    )
    assignment = forms.ChoiceField(
        required=False, choices=[("", "Anyone"), ("mine", "Assigned to me")]
    )


class OwnerChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return staff_label(obj)


class CapaChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return _capa_label(obj)


class ReviewCapaPicker(RemoteSelect):
    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?risk={self.risk_id}"
        return attrs


def _capa_field(widget):
    return CapaChoice(
        label="Preventive CAPA",
        required=False,
        queryset=None,
        widget=widget,
        empty_label="No CAPA",
        help_text="Search by number or title. Linking a CAPA leaves its actions unchanged.",
    )


class RiskForm(StyledForm, forms.Form):
    kept_fetched = ("owner", "capa")

    description = forms.CharField(label="Risk", max_length=240)
    action = TextAreaField(
        label="Action to take", max_length=4000, widget=forms.Textarea(attrs={"rows": 3})
    )
    owner = OwnerChoice(
        queryset=None, widget=RemoteSelect("risk-owners"), empty_label="Choose a staff member"
    )
    first_review_on = forms.DateField(
        label="Review date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    capa = _capa_field(RemoteSelect("risk-capas"))

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = role_holders()
        self.fields["capa"].queryset = risks.preventive_capas(actor)


class ReviewForm(RevisionForm):
    changes = TextAreaField(
        label="What changed", max_length=4000, widget=forms.Textarea(attrs={"rows": 3})
    )
    decision = forms.ChoiceField(
        choices=[("continue", "Set another review date"), ("retire", "Retire risk")],
        widget=forms.RadioSelect,
        help_text="Retiring the risk ends reviews permanently.",
    )
    next_review_on = forms.DateField(
        required=False,
        label="Next review date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Required to keep the risk active. Leave empty to retire it.",
    )
    reason = reason_field(
        label="Retirement reason",
        required=False,
        max_length=4000,
        help_text="Required only when retiring the risk.",
    )
    capa = _capa_field(ReviewCapaPicker("risk-capas"))

    def __init__(self, *args, actor, risk, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["capa"].queryset = risks.preventive_capas(actor)
        self.fields["capa"].widget.risk_id = risk.pk
