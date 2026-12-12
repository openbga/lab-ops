"""Change plans, signature and closure evidence. Choices use the same scope as their lookups."""

from django import forms
from django.forms.models import model_to_dict

from accounts.models import User
from core.change_reasons import reason_field
from core.forms import SearchFilter, StyledForm
from core.lookups import Lookup, RemoteSelect, RemoteSelectMultiple, register, staff_label
from core.modules import is_enabled, require_enabled
from core.signing_forms import SigningForm
from documents.forms import DATE, TextAreaField
from documents.models import Document
from documents.services import laboratory_today

from . import selectors, services
from .models import ChangeState


def _approvers(actor):
    selectors.require_manager(actor)
    return selectors.managers()


def _sessions(actor):
    require_enabled("training")
    return selectors.sessions(actor).select_related("version__document")


def document_label(document):
    return f"{document.number} · {document.title}"


def session_label(session):
    topic = session.topic or f"{session.version.document.number} · version {session.version.label}"
    return (
        f"{session.completed_on} · {topic} · {session.trainer} · "
        f"Training record {session.record_id}, revision {session.number}"
    )


register(
    Lookup(
        "change-approvers",
        lambda request: _approvers(request.user),
        ("first_name", "last_name", "username"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)
register(
    Lookup(
        "change-documents",
        lambda request: selectors.documents(request.user),
        ("number", "title"),
        ("number", "pk"),
        label=document_label,
    )
)
register(
    Lookup(
        "change-sessions",
        lambda request: _sessions(request.user),
        ("topic", "trainer", "version__document__number", "record__pk", "completed_on"),
        ("-completed_on", "-record_id"),
        label=session_label,
    )
)


class ChangeFilter(SearchFilter):
    state = forms.ChoiceField(
        label="Status", required=False, choices=[("", "Any status"), *ChangeState.choices]
    )
    kind = forms.ChoiceField(
        required=False,
        choices=[("", "Any kind"), ("change", "Change"), ("deviation", "Planned deviation")],
    )


class DocumentChoices(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        label = document_label(obj)
        return f"{label} · Retired" if obj.is_retired(laboratory_today()) else label


class ApproverChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return staff_label(obj)


class SessionChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return session_label(obj)


def _text(label, *, required=True, limit=2000, help_text=""):
    return TextAreaField(
        label=label,
        required=required,
        max_length=limit,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=help_text,
    )


def _revision():
    return forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class PlanForm(StyledForm, forms.Form):
    title = forms.CharField(max_length=160)
    description = _text("Description", help_text="What will change and who will do the work?")
    rationale = _text("Reason for change")
    impact = _text("Impact", help_text="Who or what will be affected, and how?")
    approver = ApproverChoice(
        queryset=User.objects.none(),
        widget=RemoteSelect("change-approvers"),
        empty_label="Choose an approver",
        help_text="Only this person can sign. They can review the draft as soon as you save it.",
    )
    effective_on = forms.DateField(label="Effective date", widget=forms.DateInput(attrs=DATE))
    documents = DocumentChoices(
        required=False,
        label="Affected documents",
        queryset=Document.objects.none(),
        widget=RemoteSelectMultiple("change-documents"),
        help_text=(
            "Each document needs a version in effect when you close the change. "
            f"Choose up to {services.MAX_WORK} documents and training topics combined."
        ),
    )
    training_topics = TextAreaField(
        label="Training topics",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="One topic per line, up to 200 characters each. Each needs a completed session.",
    )
    deviation = forms.BooleanField(
        label="Planned deviation",
        required=False,
        help_text="For a planned deviation, give a justification and an end date or scope limit.",
    )
    justification = _text("Justification", required=False)
    ends_on = forms.DateField(label="End date", required=False, widget=forms.DateInput(attrs=DATE))
    scope_limit = _text("Scope limit", required=False, limit=500)
    reason = reason_field(help_text="Explain the correction to this draft.")
    expected_revision = _revision()
    origin_revision = _revision()

    def __init__(self, *args, actor, change=None, plan=None, origin=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["approver"].queryset = _approvers(actor)
        self.fields["documents"].queryset = selectors.documents(actor)
        if plan:
            # Keep retired choices visible until the editor explicitly removes them.
            linked = plan.documents.filter(plan__record__in=selectors.records(actor))
            self.fields["documents"].queryset |= Document.objects.filter(
                pk__in=linked.values("document_id")
            )
            self.initial.update(model_to_dict(plan, fields=self.fields))
            self.initial.update(
                expected_revision=change.revision,
                documents=list(plan.documents.values_list("document_id", flat=True)),
                training_topics="\n".join(plan.training.values_list("topic", flat=True)),
            )
        else:
            del self.fields["expected_revision"], self.fields["reason"]
        if origin:
            self.initial["origin_revision"] = origin.capa.revision
        else:
            del self.fields["origin_revision"]
        if not is_enabled("training"):
            if self.initial.get("training_topics") or self.data.get("training_topics"):
                self.fields[
                    "training_topics"
                ].help_text = "Training is off. You can keep or remove existing topics."
            else:
                del self.fields["training_topics"]

    def clean_training_topics(self):
        return [t.strip() for t in self.cleaned_data["training_topics"].splitlines() if t.strip()]

    def clean_documents(self):
        chosen = list(self.cleaned_data["documents"])
        if len(chosen) != len(self["documents"].data or []):
            raise forms.ValidationError("Choose each document only once.")
        if any(item.is_retired(laboratory_today()) for item in chosen):
            raise forms.ValidationError("Remove retired documents before saving this draft.")
        return chosen


class WithdrawalForm(StyledForm, forms.Form):
    expected_revision = _revision()
    reason = reason_field(help_text="Explain why you are withdrawing the change.")


class ApprovalForm(SigningForm):
    signing_kind = "change_approval"
    expected_revision = _revision()
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)
    reason = reason_field(help_text="Explain why you approve this plan.")


class CloseForm(StyledForm, forms.Form):
    expected_revision = _revision()
    completion_note = _text(
        "Completion note",
        help_text="Describe the work completed and how you checked it against the approved plan.",
    )

    def __init__(self, *args, actor, documents, topics, **kwargs):
        super().__init__(*args, **kwargs)
        self.versions = {}
        self.sessions = {}
        for document in documents:
            key = f"version_{document.document_id}"
            self.versions[document.document_id] = key
            self.fields[key] = forms.IntegerField(
                label=document.number,
                widget=forms.HiddenInput,
                min_value=1,
                initial=document.current.pk if document.current else None,
            )
        if topics and is_enabled("training"):
            choices = _sessions(actor)
            for need in topics:
                key = f"training_{need.pk}"
                self.sessions[need.pk] = key
                self.fields[key] = SessionChoice(
                    label=need.topic,
                    queryset=choices,
                    empty_label="Choose a completed session",
                    widget=RemoteSelect("change-sessions", attrs={"class": "form-select"}),
                    error_messages={
                        "invalid_choice": "Choose the current revision of a completed session."
                    },
                )
        self.order_fields([*self.sessions.values(), "completion_note"])

    def evidence(self):
        data = self.cleaned_data
        return {
            "expected_revision": data["expected_revision"],
            "versions": {pk: data[key] for pk, key in self.versions.items()},
            "training": {pk: data[key].pk for pk, key in self.sessions.items()},
            "completion_note": data["completion_note"],
        }
