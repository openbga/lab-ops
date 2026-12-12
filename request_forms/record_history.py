"""Staff history from the immutable answers themselves.

Each intake or correction already wrote one audit event in the answer transaction.
Use it to group answers saved together, without copying values or reasons into a
second store. Apply the patient-information rule before building any revision.
"""

from collections import defaultdict

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404

from accounts.acting import hold_actor
from core import history, signoffs
from core.models import AuditEvent
from desk.models import ServiceRequest
from desk.services import locked_staff_request, settle
from jobs.locks import share_lock
from taxonomy.models import RequestCategory

from . import kinds as answers
from .models import FieldKind, FilledForm, RequestTemplate
from .request_views import request_url

FAMILY = "ticket-form"
LABEL = "Ticket form details (patient information excluded)"


def _authorize(actor, pk):
    # Ordinary ticket scope only, including closed tickets. Neither an assignment
    # nor an emergency opening grants the separate history and export actions.
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    try:
        ticket, current = locked_staff_request(current, pk)
        filled = get_object_or_404(FilledForm, request=ticket)
        # A field edit takes the template lock. A recategorized ticket follows
        # its own current category, which can differ from the form's category.
        share_lock(RequestTemplate, [filled.template_id])
        share_lock(RequestCategory, [ticket.category_id])
        settle(current, ticket)
    except ServiceRequest.DoesNotExist:
        raise Http404 from None
    return history.Subject(ticket, f"{ticket.number} · {filled.template_name}", request_url(ticket))


def ordinary_values(filled):
    # Even a staff member who can reveal an answer must never receive that
    # answer or its note in a comparison or download. Exclude the entire field
    # if any of its captured values was protected.
    protected = filled.values.filter(holds_patient_information=True).values("field_id")
    return (
        filled.values.filter(
            field__template_id=filled.template_id,
            field__holds_patient_information=False,
            reason_code="",
        )
        .exclude(field_id__in=protected)
        .order_by("pk")
    )


def answer_text(row):
    """Render one authorized answer for a comparison or export."""
    # Choices can contain commas. Separate them as lines so a single choice
    # "Red, blue" stays distinct from the two choices "Red" and "blue".
    if row.kind == FieldKind.MULTIPLE_CHOICE:
        return "\n".join(row.value or [])
    return "\n".join(answers.display(row.kind, row.value))


def _approval_signatures(ticket):
    from approvals import signing
    from approvals.runtime_models import HUMAN, End

    decisions = (
        End.objects.filter(
            Q(attempt__slot__require_signature=True, outcome__in=HUMAN) | Q(sign_off__isnull=False),
            attempt__ticket=ticket,
        )
        .select_related("sign_off", "attempt__slot")
        .order_by("sign_off__signed_at", "pk")
    )
    signatures = []
    by_answers = defaultdict(list)
    missing = False
    for end in decisions:
        shown = signing.shown_ids(end)
        if shown is None:
            # A corrupt link must not reveal a signer from another record.
            missing = True
            continue
        signature = history.Signature.from_row(
            end.sign_off,
            intact=True,
            action=f"{end.attempt.slot.name} · {end.get_outcome_display()}",
        )
        signatures.append(signature)
        by_answers[frozenset(shown)].append(signature)
    return tuple(signatures), by_answers, missing


def _read(actor, subject, *, kinds=None):
    ticket = subject.record
    filled = ticket.filled_form
    rows = {row.pk: row for row in ordinary_values(filled)}
    # Ordinary fields edited together share one typed reason. Hide that text
    # too if one of the fields is subsequently marked as patient information.
    reclassified = set(
        filled.values.filter(
            holds_patient_information=False, field__holds_patient_information=True
        ).values_list("pk", flat=True)
    )
    events = AuditEvent.objects.filter(
        object_type=filled._meta.label_lower,
        object_id=str(filled.pk),
        action__in=("request_form.filled", "request_form.values_changed"),
    ).select_related("actor")

    # Intake recorded the field keys. Only an original value of one of those
    # fields belongs to it. A later fill can also have no predecessor.
    initial = {row.key: row for row in rows.values() if row.replaces_id is None}
    batches = []
    for event in events:
        created = event.action == "request_form.filled"
        if created:
            batch = [initial[key] for key in event.after["fields"] if key in initial]
        else:
            batch = [rows[key] for key in event.after["value_ids"] if key in rows]
            if not batch:
                continue  # no patient-only corrections, even their author and time
        batches.append((event, created, batch))

    # Writes hold the same ticket lock. Value IDs give their order even across
    # a clock adjustment or a tie in the event timestamps.
    batches.sort(key=lambda item: 0 if item[1] else item[2][0].pk)
    # Use immutable IDs rather than display text. A later correction may
    # restore the same text. A newly protected field can also make the
    # precise signed revision unavailable without invalidating the decision.
    signatures, by_answers, missing = _approval_signatures(ticket)
    labels = {}
    latest_ids = {}
    current = {}
    revisions = []
    seen = set()
    for event, created, batch in batches:
        previous = current.copy()
        for row in batch:
            # Anchor comparisons to the first captured label. The stable key
            # disambiguates identical labels and survives definition changes.
            label = labels.setdefault(row.field_id, f"{row.label} [{row.key}]")
            latest_ids[row.field_id] = row.pk
            current[label] = answer_text(row)
            seen.add(row.pk)
        reason = ""
        if not created and reclassified.isdisjoint(event.after["value_ids"]):
            reason = batch[0].reason
        revisions.append(
            history.Entry(
                number=len(revisions) + 1,
                action="Form submitted" if created else "Form details changed",
                actor=signoffs.name_of(event.actor),
                at=event.occurred_at,
                reason=reason,
                changes=history.diff(previous, current),
                signatures=tuple(by_answers.get(frozenset(latest_ids.values()), ())),
                event_ids=(str(event.pk),),
                partial=not created and not reason,
            )
        )

    entries = tuple(revisions)
    values = {}
    for row in rows.values():
        if row.superseded_at is None:
            label = labels.get(row.field_id, f"{row.label} [{row.key}]")
            values[label] = answer_text(row)
    return history.History(
        family=FAMILY,
        pk=ticket.pk,
        label=LABEL,
        title=subject.title,
        url=subject.url,
        entries=entries,
        signatures=signatures,
        missing_signature=missing,
        since=entries,
        boundary="",
        incomplete=not batches
        or not batches[0][1]
        or seen != rows.keys()
        or any(e.partial for e in entries),
        current=history.diff({}, values),
        signed_boundary=None,
    )


ADAPTERS = {FAMILY: history.Adapter(LABEL, _authorize, read=_read)}
