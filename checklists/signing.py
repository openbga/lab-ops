"""Review exactly the current result of every item on one dated run."""

import json

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.acting import acting_change
from accounts.models import User
from core import history, signing_policy, signoffs
from core.lookups import staff_label
from core.models import SignOffMeaning
from core.signing import signing_attempt
from documents.services import digest_shown
from locations import quality

from . import records, selectors, services
from .models import ChecklistRun

KIND = "checklist_run"
RECORD_TYPE = ChecklistRun._meta.label_lower
MEANING = SignOffMeaning.REVIEWED
INTENT = "I reviewed the results and comments for this checklist run."


def _facts(run, revision):
    # Bind the assignment by stable ID. Later renames or template retirement cannot
    # change the receipt. Documents and follow-up work have separate visibility.
    template = run.template
    current = selectors.latest(run)
    if current.keys() != set(range(1, len(template.items) + 1)):
        return None
    items = []
    for position, label in enumerate(template.items, 1):
        row = current[position]
        items.append(
            {
                "position": position,
                "label": label,
                "result_id": row.pk,
                "outcome": row.outcome,
                "comment": row.comment,
                "recorded_by_id": row.recorded_by_id,
                "recorded_at": row.recorded_at.isoformat(),
            }
        )
    return {
        "number": run.number,
        "revision": revision,
        "title": template.title,
        "template_number": template.number,
        "due_on": run.due_on.isoformat(),
        "person_id": template.person_id,
        "team_id": template.team_id,
        "laboratory_id": template.laboratory_id,
        "intent": INTENT,
        "items": items,
    }


def _shown(run, actor, facts):
    # Changed names on an open signing page require another reading. The signed
    # record itself uses IDs so later renames leave the receipt verifiable.
    template = run.template
    people = User.objects.in_bulk({item["recorded_by_id"] for item in facts["items"]})
    authors = {pk: staff_label(person) for pk, person in people.items()}
    shown = {
        "run": facts,
        "username": actor.username,
        "roles": signoffs.roles_label(actor),
        "assignment": staff_label(template.person) if template.person_id else template.team.name,
        "laboratory": quality.label(template.laboratory),
        "authors": authors,
    }
    return {
        "kind": KIND,
        "meaning": MEANING.label,
        "facts": facts,
        "authors": authors,
        "digest": digest_shown(shown, actor),
    }


def preview(run, actor):
    """Return the facts and identity digest only to an eligible signer."""
    try:
        actor = selectors.staff(actor)
    except PermissionDenied:
        return None
    current = (
        selectors.runs(actor)
        .filter(pk=run.pk, sign_off=None, cancelled_at=None)
        .select_related("template__person", "template__team", "template__laboratory")
        .first()
    )
    if current is None:
        return None
    if signing_policy.is_independent(KIND) and current.results.filter(recorded_by=actor).exists():
        return None
    facts = _facts(current, current.revision)
    if facts is None:
        return None
    return _shown(current, actor, facts)


@signing_attempt
@acting_change
@history.change(automatic_reason=INTENT)
def sign(*, actor, run, expected_revision, shown_digest, proof, request_ref="", reason=""):
    actor, run = services.lock_run(actor, run, expected_revision)
    records.require_open(run)
    services.text("reason", reason, required=False)
    facts = _facts(run, run.revision)
    if facts is None:
        raise ValidationError("Record a result for every item before signing.")
    if shown_digest != _shown(run, actor, facts)["digest"]:
        raise ValidationError("The run or your signing details changed. Review the run again.")
    run.sign_off = signoffs.sign(
        signer=actor,
        kind=KIND,
        meaning=MEANING,
        record_type=RECORD_TYPE,
        record_id=run.pk,
        record_revision=run.revision,
        facts=facts,
        # A correction cannot remove the original author's contribution.
        contributors=set(run.results.values_list("recorded_by_id", flat=True)),
        proof=proof,
        request_ref=request_ref,
    )
    return services.save_run(actor, run, "run_signed")


def signature_intact(run, row):
    if not (
        row
        and row.pk == run.sign_off_id
        and row.kind == KIND
        and row.version == 2
        and row.meaning == MEANING
        and row.record_type == RECORD_TYPE
        and row.record_id == run.pk
        and row.record_revision == run.revision - 1
        and not run.cancelled_at
        and signoffs.intact(row)
    ):
        return False
    expected = _facts(run, row.record_revision)
    # JSON comparison also distinguishes booleans from integer IDs.
    return expected is not None and json.dumps(
        signoffs.signed(row).get("record"), sort_keys=True
    ) == json.dumps(expected, sort_keys=True)


def intact(run):
    return signature_intact(run, run.sign_off)
