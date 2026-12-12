"""Two personal attestations about an external event, before any evaluation."""

from datetime import UTC

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.acting import acting_change
from core import history, signoffs
from core.audit import snapshot
from core.models import SignOffMeaning
from core.signing import signing_attempt
from locations.quality import UNCHANGED, resolve_laboratory

from . import proficiency, signing
from .models import ProficiencyEvent
from .selectors import module_on_for

RECORD_TYPE = ProficiencyEvent._meta.label_lower
ANALYST = "proficiency_analyst"
DIRECTOR = "proficiency_director"
STATEMENT = {
    ANALYST: "I confirm my participation in the event shown here.",
    DIRECTOR: "I reviewed the analyst’s attestation for this event.",
}
MEANING = {ANALYST: SignOffMeaning.VERIFIED, DIRECTOR: SignOffMeaning.REVIEWED}


def _person(account):
    return {**signing.person(account), "username": account.username}


def _attestation(row):
    return {
        "id": row.pk,
        "name": row.signer_name,
        "username": row.signer_username,
        "signed_at": row.signed_at.astimezone(UTC).isoformat(timespec="microseconds"),
        "checksum": row.checksum,
        "statement": STATEMENT[ANALYST],
    }


def _facts(event, kind):
    return {
        "number": event.number,
        "program": event.program,
        "reference": event.reference,
        "due_on": signing.day(event.due_on),
        "laboratory": signing.laboratory_fact(event),
        "analyst": _person(event.analyst),
        "director": _person(event.director),
        "statement": STATEMENT[kind],
        "analyst_attestation": _attestation(event.analyst_sign_off) if kind == DIRECTOR else None,
    }


# The names and laboratory label are snapshots. The two signatures must agree
# on identities and event details even if a name changed between signatures.
def _identity(facts):
    return (
        facts["program"],
        facts["reference"],
        facts["due_on"],
        facts["laboratory"]["id"],
        facts["analyst"]["id"],
        facts["director"]["id"],
    )


_PERSON = {**signing.PERSON, "username": signing.NONBLANK}
_DETAILS = {
    "program": signing.NONBLANK,
    "reference": signing.NONBLANK,
    "due_on": signing.DAY,
    "laboratory": {"id": signing.Optional(signing.NUMBER), "label": signing.NONBLANK},
    "analyst": _PERSON,
    "director": _PERSON,
}


def _signed_details(event, row, kind):
    if (
        row is None
        or row.kind != kind
        or row.meaning != MEANING[kind]
        or row.record_type != RECORD_TYPE
        or row.record_id != event.pk
        or row.version != 2
        or not signoffs.intact(row)
        or not 0 < row.record_revision < event.revision
    ):
        return None
    facts = signoffs.signed(row).get("record")
    if not signing._shaped(facts, _DETAILS):
        return None
    person = facts["analyst" if kind == ANALYST else "director"]
    signer = {"id": row.signed_by_id, "name": row.signer_name, "username": row.signer_username}
    if (
        facts.get("number") != event.number
        or facts.get("statement") != STATEMENT[kind]
        or facts["analyst"]["id"] == facts["director"]["id"]
        or person != signer
        or "analyst_attestation" not in facts
        or (kind == ANALYST and facts["analyst_attestation"] is not None)
    ):
        return None
    if row.pk in (event.analyst_sign_off_id, event.director_sign_off_id) and _identity(facts) != (
        event.program,
        event.reference,
        signing.day(event.due_on),
        event.laboratory_id,
        event.analyst_id,
        event.director_id,
    ):
        return None
    return facts


def signature_intact(event, sign_off):
    """Check the current receipt or a retained receipt from before a correction."""
    if sign_off.kind == ANALYST:
        return _signed_details(event, sign_off, ANALYST) is not None
    facts = _signed_details(event, sign_off, DIRECTOR)
    if not facts:
        return False
    prior = facts.get("analyst_attestation")
    if not isinstance(prior, dict) or type(prior.get("id")) is not int:
        return False
    if sign_off.pk == event.director_sign_off_id:
        analyst = event.analyst_sign_off
    else:
        # Read superseded analyst receipts once for the whole history.
        if not hasattr(event, "_analyst_receipts"):
            event._analyst_receipts = (
                signoffs.for_record(RECORD_TYPE, event.pk).filter(kind=ANALYST).in_bulk()
            )
        analyst = event._analyst_receipts.get(prior["id"])
    signed = _signed_details(event, analyst, ANALYST)
    return bool(
        signed
        and analyst.record_revision + 1 == sign_off.record_revision
        and _identity(signed) == _identity(facts)
        and prior == _attestation(analyst)
    )


def analyst_intact(event):
    row = event.analyst_sign_off
    return row is not None and row.kind == ANALYST and signature_intact(event, row)


def signatures_intact(event):
    row = event.director_sign_off
    return row is not None and row.kind == DIRECTOR and signature_intact(event, row)


def assignments_eligible(event):
    return (
        event.analyst_id != event.director_id
        and proficiency.analysts().filter(pk=event.analyst_id).exists()
        and proficiency.directors().filter(pk=event.director_id).exists()
    )


def _eligible(user, event):
    return (
        event.acceptable is None
        and not event.director_sign_off_id
        and module_on_for(user)
        and assignments_eligible(event)
    )


def can_sign_analyst(user, event):
    return user.pk == event.analyst_id and not event.analyst_sign_off_id and _eligible(user, event)


def can_sign_director(user, event):
    return user.pk == event.director_id and _eligible(user, event) and analyst_intact(event)


def preview(event, actor):
    """The facts and digest to display for the assigned person's next signature."""
    if can_sign_analyst(actor, event):
        kind = ANALYST
    elif can_sign_director(actor, event):
        kind = DIRECTOR
    else:
        return None
    facts = _facts(event, kind)
    return {
        "kind": kind,
        "meaning": MEANING[kind].label,
        "facts": facts,
        "digest": signing.facts_digest(facts, actor),
    }


def _sign(kind, actor, event, expected_revision, shown_digest, proof, request_ref, reason):
    event, actor = proficiency.lock_event(actor, event, expected_revision)
    if kind == ANALYST:
        if actor.pk != event.analyst_id:
            raise PermissionDenied("Only the assigned analyst can sign this attestation.")
        if event.analyst_sign_off_id:
            raise ValidationError("The analyst has already signed this event.")
    else:
        if actor.pk != event.director_id or not proficiency.can_manage(actor):
            raise PermissionDenied("Only the assigned director can sign this review.")
        if not analyst_intact(event):
            raise ValidationError("A valid analyst attestation is required before review.")
    if event.director_sign_off_id or event.acceptable is not None:
        raise ValidationError("This event has already been reviewed.")
    try:
        event.analyst, event.director = proficiency.hold_participants(event.analyst, event.director)
        event.laboratory = resolve_laboratory(UNCHANGED, current_id=event.laboratory_id)
    except ValidationError as exc:
        # The signing page has no editable assignment or laboratory fields.
        raise ValidationError(exc.messages) from exc
    signer = event.analyst if kind == ANALYST else event.director
    facts = _facts(event, kind)
    if signing.facts_digest(facts, signer) != shown_digest:
        raise ValidationError(signing.SIGNED_CHANGED)
    before = snapshot(event)
    row = signoffs.sign(
        signer=signer,
        kind=kind,
        meaning=MEANING[kind],
        record_type=RECORD_TYPE,
        record_id=event.pk,
        record_revision=event.revision,
        facts=facts,
        contributors={event.analyst_id},
        proof=proof,
        request_ref=request_ref,
    )
    if kind == ANALYST:
        event.analyst_sign_off = row
        action = "proficiency.analyst_signed"
    else:
        event.director_sign_off = row
        action = "proficiency.director_signed"
    return proficiency._save_event(signer, event, action, before, reason=reason or STATEMENT[kind])


@signing_attempt
@acting_change
@history.change
def sign_analyst(
    *, actor, event, expected_revision, shown_digest, proof, request_ref="", reason=""
):
    return _sign(ANALYST, actor, event, expected_revision, shown_digest, proof, request_ref, reason)


@signing_attempt
@acting_change
@history.change
def sign_director(
    *, actor, event, expected_revision, shown_digest, proof, request_ref="", reason=""
):
    return _sign(
        DIRECTOR, actor, event, expected_revision, shown_digest, proof, request_ref, reason
    )
