"""The upload field shared by ticket and reply forms."""

from collections import Counter
from dataclasses import dataclass

from django import forms
from django.core.exceptions import ValidationError

from . import scanning
from .inspection import ACCEPT, ALLOWED_TEXT, clean_name, inspect_upload
from .limits import human_size, max_entry_bytes, max_file_bytes, max_files
from .services import check_batch


@dataclass
class FileSelection:
    """Only filenames make the round trip after validation. Bytes always come from FILES."""

    uploads: list
    previous: list[str]
    omit_missing: bool

    def missing_names(self):
        if self.omit_missing:
            return []
        chosen = Counter(clean_name(upload.name) for upload in self.uploads)
        return list((Counter(self.previous) - chosen).elements())

    def names_to_reselect(self):
        return [clean_name(upload.name) for upload in self.uploads] + self.missing_names()


class FilesInput(forms.FileInput):
    """One or several files; on a phone the picker offers the camera and photo library (accept
    includes image/*, and there is no capture attribute, which would force the camera)."""

    allow_multiple_selected = True
    template_name = "django/forms/widgets/attachment_files.html"

    def __init__(self, attrs=None, *, single=False):
        self.single = single
        super().__init__(
            {
                "accept": ACCEPT,
                "multiple": not single,
                "data-vr-files": "",
                "data-max-files": "1" if single else str(max_files()),
                "data-max-file-bytes": str(max_file_bytes()),
                "data-max-total-bytes": str(max_entry_bytes()),
                **(attrs or {}),
            }
        )

    def value_from_datadict(self, data, files, name):
        uploads = super().value_from_datadict(data, files, name) or []
        if not isinstance(uploads, (list, tuple)):
            uploads = [uploads]
        key = f"{name}-previous"
        previous = data.getlist(key) if hasattr(data, "getlist") else data.get(key, [])
        if isinstance(previous, str):
            previous = [previous]
        return FileSelection(
            uploads, [clean_name(item) for item in previous], data.get(f"{name}-omit") == "yes"
        )

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        # The form and the drop target both label this control. Announce the action
        # once and keep the limits alongside any existing help and field errors.
        attributes = context["widget"]["attrs"]
        if field_id := attributes.get("id"):
            attributes["aria-labelledby"] = f"{field_id}-action"
            existing = attributes.get("aria-describedby", "")
            attributes["aria-describedby"] = f"{existing} {field_id}-limits".strip()
        context["widget"].update(
            {
                "allowed": ALLOWED_TEXT,
                "scanning": scanning.enabled(),
                "single": self.single,
                "max_files": max_files(),
                "max_file": human_size(min(max_file_bytes(), max_entry_bytes())),
                "max_total": human_size(max_entry_bytes()),
                "previous": value or [],
            }
        )
        return context


class AttachmentsField(forms.FileField):
    """Cleans to a list of attachments.inspection.Inspected (possibly empty). Every file is
    checked by its content; any refused file fails the field with a message per file, and the
    message asks to choose the files again (a browser never refills a file input)."""

    widget = FilesInput

    def __init__(self, *, audience="staff", single=False, **kwargs):
        self.audience = audience
        self.single = single
        if single:
            kwargs.setdefault("widget", FilesInput(single=True))
        kwargs.setdefault("required", False)
        kwargs.setdefault("label", "Files")
        kwargs.setdefault(
            "help_text",
            "Photos, scans and documents. Clients see files on replies; files on notes stay "
            "internal."
            if audience == "staff"
            else "Photos, scans and documents for the laboratory.",
        )
        super().__init__(**kwargs)

    def to_python(self, data):
        return data

    def bound_data(self, data, initial):
        return data.names_to_reselect()

    def clean(self, data, initial=None):
        if isinstance(data, FileSelection):
            missing = data.missing_names()
            if missing:
                raise ValidationError(
                    "Choose these files again or confirm you want to leave them out: %(names)s.",
                    params={"names": ", ".join(missing)},
                    code="missing_files",
                )
            data = data.uploads
        uploads = [item for item in (data if isinstance(data, list | tuple) else [data]) if item]
        if not uploads:
            if self.required:
                raise ValidationError(self.error_messages["required"], code="required")
            return []
        if self.single and len(uploads) > 1:
            raise ValidationError("Choose one file.", code="count")
        if len(uploads) > max_files():
            raise ValidationError(
                f"Attach at most {max_files()} files at a time. Choose the files again.",
                code="count",
            )
        # Declared sizes first, so a batch known to be too large is refused before any file is
        # read into memory. The service checks the real bytes again.
        declared = sum(int(getattr(upload, "size", 0) or 0) for upload in uploads)
        if declared > max_entry_bytes():
            raise ValidationError(
                f"The files add up to {human_size(declared)}; the limit is "
                f"{human_size(max_entry_bytes())} at a time. Choose the files again.",
                code="total",
            )
        errors, inspected = [], []
        for upload in uploads:
            try:
                inspected.append(inspect_upload(upload))
            except ValidationError as error:
                errors.extend(error.messages)
        if not errors:
            try:
                check_batch(inspected)
            except ValidationError as error:
                errors.extend(error.messages)
        if errors:
            errors.append("Choose the files again: a browser cannot keep them after an error.")
            raise ValidationError(errors)
        return inspected


class WithdrawForm(forms.Form):
    reason = forms.CharField(
        label="Reason for withdrawal",
        help_text="Staff can see the reason. Clients lose access to the file. Only supervisors "
        "can download a withdrawn file, and only if its scan status allows it.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
