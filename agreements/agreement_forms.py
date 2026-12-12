"""One agreement form for suppliers and clients. Only a client has a reviewer."""

from django import forms

from attachments.forms import AttachmentsField
from clients.permissions import require_client_manager
from core.change_reasons import reason_field
from core.forms import GroupedForm, SearchFilter, StaffChoiceField
from core.ids import whole_number
from core.lookups import Lookup, RemoteSelect, register, staff_label
from core.modules import require_enabled
from nonconformance.forms import RevisionForm, TextAreaField
from training.personnel.forms import EvidenceInput

from . import selectors
from .models import Outcome


def _reviewers(request):
    require_enabled(selectors.MODULE)
    require_client_manager(request.user)
    client = selectors.client_for(request.user, whole_number(request.GET.get("client")))
    return selectors.people(request.user, client)


register(
    Lookup(
        "agreement-reviewers",
        _reviewers,
        ("username", "first_name", "last_name"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


class ReviewerPicker(RemoteSelect):
    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?client={self.client_id}"
        return attrs


class ReviewerChoice(StaffChoiceField):
    def label_from_instance(self, obj):
        return staff_label(obj)


class AgreementFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("open", "Open"), ("ended", "Ended")],
    )


DATE = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


class AgreementForm(GroupedForm, RevisionForm):
    title = forms.CharField(max_length=160)
    starts_on = forms.DateField(widget=DATE)
    ends_on = forms.DateField(
        widget=DATE,
        required=False,
        help_text="Last day of the term. Leave blank for an open-ended term.",
    )
    reviewer = ReviewerChoice(
        empty_label="Choose a staff member",
        widget=ReviewerPicker("agreement-reviewers"),
        help_text="Only this person can record a review.",
    )
    review_due_on = forms.DateField(widget=DATE)
    files = AttachmentsField(
        label="Agreement file",
        required=True,
        single=True,
        widget=EvidenceInput(single=True),
        help_text="Attach a copy of the agreement.",
    )
    reason = reason_field(label="Reason for change")
    groups = (
        ("Agreement", (("title", "col-12"), ("starts_on", "col-md-6"), ("ends_on", "col-md-6"))),
        ("Review", (("reviewer", "col-md-6"), ("review_due_on", "col-md-6"))),
        ("File", (("files", "col-12"),)),
        ("Change", (("reason", "col-12"),)),
    )

    def __init__(self, *args, actor, client, agreement, **kwargs):
        super().__init__(*args, **kwargs)
        if client:
            reviewer = self.fields["reviewer"]
            reviewer.widget.client_id = client.pk
            reviewer.queryset = selectors.people(actor, client)
            if agreement and agreement.reviews.exists():
                due = self.fields["review_due_on"]
                due.required = False
                due.help_text = "Leave blank if no further review is scheduled."
        else:
            self.fields.pop("reviewer")
            self.fields.pop("review_due_on")
        if agreement:
            self.fields["files"].required = False
            self.fields["files"].help_text = (
                "Leave blank to keep the current file or choose a replacement. "
                "Earlier files stay on the agreement."
            )
        else:
            self.fields.pop("reason")


class ReviewForm(RevisionForm):
    reviewed_on = forms.DateField(widget=DATE)
    outcome = forms.ChoiceField(
        choices=[("", "Choose an outcome"), *Outcome.choices],
        help_text="Recommending an end leaves the agreement open.",
    )
    note = TextAreaField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="If correcting an earlier review, explain the change. Both reviews are kept.",
    )
    next_due_on = forms.DateField(
        label="Next review due on",
        widget=DATE,
        required=False,
        help_text="Enter a date after the review or leave blank to clear the due date.",
    )


class EndForm(RevisionForm):
    reason = reason_field(
        label="Reason for ending",
        help_text="Ending locks this agreement. Its files and history stay available.",
    )
