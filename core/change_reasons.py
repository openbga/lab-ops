"""Reasons typed for one change or selected from the laboratory's shared list."""

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from accounts.acting import hold_actor
from accounts.roles import has_role

from . import history
from .audit import record_event
from .models import ChangeReason


def resolve_reason(reason):
    """Resolve a catalog entry under the same lock as the change. Freeze its wording."""
    if isinstance(reason, ChangeReason) and reason.pk:
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("Resolve a saved reason inside the change transaction.")
        try:
            reason = ChangeReason.objects.select_for_update().get(pk=reason.pk, active=True).text
        except ChangeReason.DoesNotExist:
            raise ValidationError({"reason": "Choose an active reason or type your own."}) from None
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError({"reason": "Give a reason for this change."})
    return reason.strip()


class ReasonInput(forms.Textarea):
    """Offer a saved phrase beside the editable multi-line explanation when configured."""

    template_name = "django/forms/widgets/change_reason.html"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        options = list(
            ChangeReason.objects.filter(active=True).order_by("text").values_list("text", flat=True)
        )
        if options:
            ident = context["widget"]["attrs"].get("id", name)
            select = forms.Select(
                attrs={
                    "id": f"{ident}_choices",
                    "aria-label": "Insert a saved reason",
                    "data-vr-insert-reason": ident,
                },
                choices=[("", "Insert a saved reason…"), *((text, text) for text in options)],
            )
            context["chooser"] = select.get_context(f"{name}_choices", "", {})["widget"]
        return context


class ReasonField(forms.CharField):
    def to_python(self, value):
        return super().to_python(value).replace("\r\n", "\n").replace("\r", "\n")


def reason_field(**options):
    """Store the exact text the signer saw, including any edits."""
    return ReasonField(
        **{
            "label": "Reason",
            "max_length": 2000,
            "help_text": "Give the reason for the change. It stays in the record's history.",
            "widget": ReasonInput(attrs={"class": "form-control", "rows": 2}),
            **options,
        }
    )


def _snapshot(row):
    return {"text": row.text, "active": row.active, "revision": row.revision}


@transaction.atomic
@history.change
def save_reason(*, actor, text, reason="", entry_id=None, expected_revision=0, active=True):
    """Add, revise or retire wording without affecting decisions already made."""
    actor = hold_actor(actor)
    if actor is None or not has_role(actor, "admin"):
        raise PermissionDenied
    if type(active) is not bool or type(expected_revision) is not int:
        raise ValidationError("Check the status and revision of the saved reason.")
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text.strip()) > 200
        or len(text.splitlines()) > 1
    ):
        raise ValidationError({"text": "Enter one line of up to 200 characters."})
    text = text.strip()
    if entry_id is None:
        if expected_revision or not active:
            raise ValidationError("A new reason must be active.")
        row, before = ChangeReason(text=text), {}
    else:
        row = ChangeReason.objects.select_for_update().get(pk=entry_id)
        if row.revision != expected_revision:
            raise ValidationError("The saved reason changed. Reload it before editing.")
        reason = resolve_reason(reason)
        if row.text == text and row.active == active:
            raise ValidationError("Change the wording or its active status.")
        history.track("change-reason", row)
        before = _snapshot(row)
        row.text, row.active = text, active
        row.revision += 1
    try:
        with transaction.atomic():
            row.save()
    except IntegrityError as error:
        if ChangeReason.objects.filter(text=text).exclude(pk=row.pk).exists():
            raise ValidationError({"text": "A saved reason already uses this wording."}) from error
        raise
    if not before:
        history.track("change-reason", row, created=True)
    record_event(
        actor=actor,
        action="lab.change_reason_updated" if before else "lab.change_reason_added",
        obj=row,
        before=before,
        after=_snapshot(row),
        reason=reason,
    )
    return row
