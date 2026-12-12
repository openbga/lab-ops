"""Changes to one staff member's assignments and credentials."""

from django import forms

from accounts.models import User
from attachments.forms import AttachmentsField, FilesInput
from attachments.inspection import ALLOWED_EXTENSIONS, clean_name, extension_of
from core.change_reasons import reason_field
from core.forms import GroupedForm, StyledForm
from core.lookups import RemoteSelect, staff_label
from documents.models import Version
from training.forms import VersionChoice

from . import selectors
from .models import CredentialKind


class PersonPicker(RemoteSelect):
    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?person={self.person_id}"
        return attrs


class SupervisorChoice(forms.ModelChoiceField):
    def label_from_instance(self, person):
        return staff_label(person)


class SupervisorForm(StyledForm, forms.Form):
    supervisor = SupervisorChoice(
        queryset=User.objects.none(),
        widget=PersonPicker("personnel-supervisors"),
        required=False,
        empty_label="Not assigned",
        help_text="Choose a supervisor or clear the selection to end the assignment.",
    )
    reason = reason_field()
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    def __init__(self, *args, person, eligible, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["supervisor"]
        field.widget.person_id = person.pk
        if eligible:
            field.queryset = selectors.supervisors().exclude(pk=person.pk)
        else:
            field.disabled = True
            field.help_text = "Only removal is available for a former staff member."


class PositionForm(StyledForm, forms.Form):
    version = VersionChoice(
        label="Document version",
        queryset=Version.objects.none(),
        widget=PersonPicker("personnel-positions"),
        required=False,
        empty_label="Not assigned",
        help_text="Choose a version in effect or clear the selection to remove the link.",
    )
    reason = reason_field()
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    def __init__(self, *args, actor, person, eligible, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["version"]
        field.widget.person_id = person.pk
        if eligible:
            field.queryset = selectors.versions(actor, person)
        else:
            field.disabled = True
            field.help_text = "Only removal is available for a former staff member."


class EvidenceInput(FilesInput):
    """Keep the shared retry prompt without echoing uploaded names, even in errors."""

    def value_from_datadict(self, data, files, name):
        selection = super().value_from_datadict(data, files, name)
        for upload in selection.uploads:
            ext = extension_of(clean_name(upload.name))
            upload.name = f"evidence.{ext}" if ext in ALLOWED_EXTENSIONS else "evidence"
        if selection.previous:
            # A new selection replaces the entire single-file field.
            selection.previous = [] if selection.uploads else ["Evidence file"]
        return selection


DATE = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


class CredentialForm(GroupedForm, StyledForm, forms.Form):
    kind = forms.ChoiceField(label="Type", choices=[("", "Choose a type"), *CredentialKind.choices])
    name = forms.CharField(max_length=160)
    issuer = forms.CharField(max_length=160)
    identifier = forms.CharField(label="Credential number", max_length=100, required=False)
    issued_on = forms.DateField(label="Issued on", widget=DATE)
    valid_until = forms.DateField(
        label="Valid until",
        widget=DATE,
        required=False,
        help_text="Last day of validity. Leave blank if there is no end date.",
    )
    files = AttachmentsField(
        label="Evidence file",
        single=True,
        widget=EvidenceInput(single=True),
        help_text="Attach a copy of the credential.",
    )
    groups = (
        (
            "Credential details",
            (
                ("kind", "col-sm-6"),
                ("name", "col-sm-6"),
                ("issuer", "col-sm-6"),
                ("identifier", "col-sm-6"),
                ("issued_on", "col-sm-6"),
                ("valid_until", "col-sm-6"),
            ),
        ),
        ("Evidence", (("files", "col-12"), ("remove_file", "col-12"))),
        ("Correction", (("reason", "col-12"),)),
    )


class CorrectionForm(CredentialForm):
    remove_file = forms.BooleanField(
        label="Remove current file",
        required=False,
        help_text="The file stays in Evidence history.",
    )
    reason = reason_field(label="Correction reason")
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)

    def __init__(self, *args, credential, **kwargs):
        super().__init__(*args, **kwargs)
        if credential.evidence_id:
            self.fields["files"].help_text = (
                "Leave blank to keep the current file or choose a replacement. "
                "Earlier files stay in Evidence history."
            )
        else:
            self.fields.pop("remove_file")


class WithdrawForm(StyledForm, forms.Form):
    reason = reason_field(
        label="Withdrawal reason",
        help_text="Withdrawal keeps the credential and its evidence in the record.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
