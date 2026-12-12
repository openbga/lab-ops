"""A staff member acknowledges the assigned wording and signs their own response."""

import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core import history, signoffs
from core.models import SignOffMeaning
from core.signing import signing_attempt
from documents.services import add_months, day_of
from training.services import _text

from . import selectors, services
from .models import DeclarationAssignment, DeclarationResponse

KIND = "staff_declaration"
RECORD_TYPE = DeclarationAssignment._meta.label_lower
MEANING = SignOffMeaning.ACKNOWLEDGED
INTENT = "I acknowledge the statement and confirm that my response is accurate."


def _shown(response, person, revision):
    record = response.assignment
    return {
        "number": record.number,
        "revision": revision,
        "title": record.title,
        "statement": record.statement,
        "person": person,
        "repeat_months": record.repeat_months,
        "first_due_on": record.first_due_on.isoformat(),
        "due_on": response.due_on.isoformat(),
        "signed_on": response.signed_on.isoformat(),
        "next_due_on": response.next_due_on.isoformat(),
        "intent": INTENT,
    }


def _answers(response):
    return {
        "has_interest": response.has_interest,
        "disclosure": response.disclosure,
        "reason": response.reason,
    }


def _prepare(assignment, signer, moment):
    day = day_of(moment)
    response = DeclarationResponse(
        assignment=assignment,
        due_on=assignment.next_due_on,
        signed_on=day,
        next_due_on=add_months(day, assignment.repeat_months),
    )
    person = {
        "id": signer.pk,
        "name": signoffs.name_of(signer),
        "username": signer.username,
        "roles": signoffs.roles_label(signer),
    }
    facts = _shown(response, person, assignment.revision)
    return response, {
        "kind": KIND,
        "meaning": MEANING.label,
        "facts": facts,
        "digest": signoffs.checksum_of(json.dumps(facts, sort_keys=True)),
        "early": day < response.due_on and assignment.responses.exists(),
    }


def preview(assignment, actor):
    """Recheck the assignee's live access and show the identity that would sign."""
    current = (
        selectors.records(actor)
        .filter(pk=assignment.pk, person_id=actor.pk, stopped_at__isnull=True)
        .select_related("person")
        .first()
    )
    if current is None:
        return None
    return _prepare(current, current.person, timezone.now())[1]


@signing_attempt
@transaction.atomic
@history.change(automatic_reason="Signed the staff declaration.")
def sign(
    *,
    actor,
    assignment,
    expected_revision,
    shown_digest,
    proof,
    has_interest,
    disclosure="",
    reason="",
    request_ref="",
):
    actor, assignment = services.lock_assignment(actor, assignment, expected_revision, manage=False)
    # Use the same instant for the receipt and the laboratory day, even across midnight.
    moment = timezone.now()
    response, shown = _prepare(assignment, actor, moment)
    if shown_digest != shown["digest"]:
        raise ValidationError("The signing details changed. Reload the declaration before signing.")
    if type(has_interest) is not bool:
        raise ValidationError({"has_interest": "Choose whether you have an interest to disclose."})
    response.has_interest = has_interest
    response.disclosure = _text("disclosure", disclosure, required=has_interest)
    if not has_interest and response.disclosure:
        raise ValidationError({"disclosure": "Choose Yes to disclose an interest."})
    response.reason = _text("reason", reason, required=shown["early"])
    response.sign_off = signoffs.sign(
        signer=actor,
        kind=KIND,
        meaning=MEANING,
        record_type=RECORD_TYPE,
        record_id=assignment.pk,
        record_revision=assignment.revision,
        facts=shown["facts"] | _answers(response),
        contributors={actor.pk},
        proof=proof,
        request_ref=request_ref,
        signed_at=moment,
    )
    response.save()
    assignment.next_due_on = response.next_due_on
    services.save_change(actor, assignment, "signed")
    return response


def intact(response):
    """Verify the receipt against the immutable response, including the identity as signed."""
    row = response.sign_off
    record = response.assignment
    if not (
        row.version == 2
        and row.kind == KIND
        and row.meaning == MEANING
        and row.record_type == RECORD_TYPE
        and row.record_id == record.pk
        and row.signed_by_id == record.person_id
        and signoffs.intact(row)
        and 0 < row.record_revision < record.revision
    ):
        return False
    signed = signoffs.signed(row)
    expected = _shown(response, signed["signer"], row.record_revision) | _answers(response)
    # JSON comparison distinguishes a boolean response from the integers 0 and 1.
    return json.dumps(signed.get("record"), sort_keys=True) == json.dumps(expected, sort_keys=True)
