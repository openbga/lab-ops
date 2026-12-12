from django import forms

from core import modules
from core.forms import REASON_HELP, GroupedForm, SearchFilter, StyledForm
from links.models import ExternalSystem, LinkAttachment

from . import incident_selectors as selectors
from .incident_models import FACTORS, NOTICE_DATES, IncidentRevision
from .incident_services import DETAILS


class IncidentFilter(SearchFilter):
    year = forms.IntegerField(label="Discovery year", required=False, min_value=1, max_value=9999)


class RecordChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        link = obj.link
        text = f"{link.system.name} · {link.get_record_type_display()} {link.identifier}"
        return text + (" (removed from ticket)" if obj.removed_at else "")


def _rows(*fields):
    return tuple((field, "col-12") for field in fields)


class IncidentForm(StyledForm, GroupedForm, forms.ModelForm):
    class Meta:
        model = IncidentRevision
        fields = DETAILS
        widgets = {
            key: forms.Textarea(attrs={"rows": 2})
            for key in (
                "description",
                "discovery",
                "containment",
                "mitigation",
                "outcome",
                *FACTORS,
                "conclusion",
            )
        }
        widgets.update(
            {
                key: forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
                for key in ("discovered_on", "contained_on", "mitigated_on", *NOTICE_DATES)
            }
        )
        labels = {"secretary_on": "HHS Secretary"}

    groups = (
        ("Discovery", _rows("number", "description", "discovered_on", "discovery")),
        ("Systems and records", _rows("systems", "attachments")),
        (
            "Response",
            _rows(
                "containment", "contained_on", "mitigation", "mitigated_on", "outcome", "quality"
            ),
        ),
        ("Breach assessment", _rows(*FACTORS, "conclusion")),
        ("Dates notice was given", _rows("individuals_on", "secretary_on", "media_on")),
        ("Change history", _rows("reason")),
    )
    number = forms.CharField(
        label="Ticket number",
        max_length=20,
        help_text="Use a ticket you can open, such as REQ-000123. The ticket cannot change later.",
    )
    systems = forms.ModelMultipleChoiceField(
        label="External systems", queryset=ExternalSystem.objects.none(), required=False
    )
    attachments = RecordChoices(
        label="Records on this ticket",
        queryset=LinkAttachment.objects.none(),
        required=False,
        help_text="Choose non-person records already linked to this ticket.",
    )
    quality = forms.CharField(
        label="Nonconformance or CAPA number",
        required=False,
        max_length=24,
        help_text="Link existing corrective work, for example NC-000123 or CAPA-000123.",
    )
    reason = forms.CharField(
        max_length=500, widget=forms.Textarea(attrs={"rows": 2}), help_text=REASON_HELP
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    ticket_revision = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, user, ticket, previous, **kwargs):
        super().__init__(*args, **kwargs)
        if ticket or previous:
            del self.fields["number"]
        elif selectors.may_record_standalone(user):
            self.fields["number"].required = False
            self.fields["number"].help_text += " Leave blank for an incident without a ticket."
        if ticket:
            self.initial["ticket_revision"] = ticket.revision
            self.fields["attachments"].queryset = selectors.attachments(ticket, previous)
        else:
            del self.fields["ticket_revision"], self.fields["attachments"]
        self.fields["systems"].queryset = selectors.systems(previous)
        if not modules.is_enabled("nonconformance"):
            del self.fields["quality"]
        if previous:
            self.initial.update({key: getattr(previous, key) for key in DETAILS})
            self.initial["expected_revision"] = previous.revision
            if quality := selectors.quality_record(user, previous):
                self.initial["quality"] = quality.number
            records = list(previous.records.all())
            self.initial["systems"] = [r.system_id for r in records if r.system_id]
            self.initial["attachments"] = [r.attachment_id for r in records if r.attachment_id]
        else:
            del self.fields["reason"], self.fields["expected_revision"]
