"""Form history stays separate from the optional, audited current patient information."""

from dataclasses import dataclass, field

from django.db.models import Q

from accounts.roles import require_capability
from core.history import EXPORT_REFUSAL, History, read_subject_history
from core.protection import ProtectionError
from links.models import LinkAttachment
from links.services import reveal_person_key
from request_forms.models import FieldValue
from request_forms.record_history import answer_text
from request_forms.services import reveal_value

from .errors import ExportUnavailable


@dataclass(repr=False)
class Answers:
    history: History | None = None
    patient_values: list[tuple[str, str]] = field(default_factory=list)
    patient_targets: list[FieldValue] = field(default_factory=list)
    key_targets: list[LinkAttachment] = field(default_factory=list)


def _include_patient(actor, ticket, filled, answers):
    if filled:
        # Only select IDs. The reveal service checks scope and reads each value,
        # including an answer marked as patient information after capture.
        ids = filled.values.filter(
            Q(holds_patient_information=True) | Q(field__holds_patient_information=True),
            field__template_id=filled.template_id,
            superseded_at__isnull=True,
            value__isnull=False,
        ).values_list("pk", flat=True)
        for pk in ids:
            row = reveal_value(actor=actor, value_id=pk)
            answers.patient_values.append((f"{row.label} [{row.key}]", answer_text(row)))
            answers.patient_targets.append(FieldValue(pk=pk))

    active = ticket.link_attachments.filter(is_person=True, removed_at__isnull=True)
    if attachment := active.only("pk").first():
        link = reveal_person_key(actor=actor, attachment_id=attachment.pk)
        label = f"{link.get_record_type_display()} key · {link.system.name}"
        if link.identifier_scheme:
            label += f" · {link.identifier_scheme}"
        answers.patient_values.append((label, link.identifier))
        answers.key_targets.append(attachment)


def read_answers(actor, ticket, *, include_patient):
    """Called under the export's actor and ticket locks, after reveal confirmation."""
    if include_patient:
        require_capability(actor, "view_patient_information")
    answers = Answers()
    filled = getattr(ticket, "filled_form", None)
    try:
        if filled:
            _, answers.history = read_subject_history(actor, "ticket-form", ticket.pk)
            if answers.history.export_blocked:
                raise ExportUnavailable(EXPORT_REFUSAL)
        if include_patient:
            _include_patient(actor, ticket, filled, answers)
    except ProtectionError, FieldValue.DoesNotExist, LinkAttachment.DoesNotExist:
        raise ExportUnavailable("A form answer or record key could not be read.") from None
    return answers
