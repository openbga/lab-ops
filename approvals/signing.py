"""Evidence for a staff decision on one immutable ask.

Only the authorized preview contains display text. The signature binds the selected
answer rows and their presentation without copying values into another history.
"""

import json
import re
from dataclasses import dataclass

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import OperationalError
from django.db.models import Case, F, Q, When
from django.utils.crypto import constant_time_compare, salted_hmac

from core import signoffs
from core.models import SignOffMeaning
from jobs.locks import is_lock_unavailable, share_lock
from request_forms import kinds
from request_forms.models import RequestTemplate, TemplateField
from request_forms.protection import read

from .runtime_models import HUMAN, Outcome, State

KIND = "ticket_approval"
RECORD = "approvals.attempt"


@dataclass(frozen=True, repr=False)
class Preview:
    boundary: str
    answers: tuple[tuple[str, tuple[str, ...]], ...]
    has_withheld: bool


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _step(attempt):
    slot = attempt.slot
    return {
        "ticket_id": attempt.ticket_id,
        "attempt_id": attempt.pk,
        "slot_id": slot.pk,
        "step_id": slot.step_id,
        "step_revision": slot.step_revision,
        "position": slot.position,
        "name": slot.name,
        "instructions": slot.instructions,
    }


def _read(actor, attempt):
    from request_forms.record_history import ordinary_values

    ticket = attempt.ticket
    filled = ticket.filled_form
    # Keep row IDs even for withheld answers. Only fetch display text for
    # ordinary rows, applying the history reader's policy in the same query.
    rows = (
        filled.values.filter(superseded_at=None)
        .annotate(visible=Q(pk__in=ordinary_values(filled).values("pk")))
        .annotate(shown=Case(When(visible=True, then=F("value"))))
        .values_list("pk", "label", "kind", "shown", "visible")
    )
    answer_ids, shown_ids, answers = [], [], []
    for pk, label, kind, value, visible in rows:
        answer_ids.append(pk)
        if not visible:
            continue
        shown_ids.append(pk)
        answers.append((label, tuple(kinds.display(kind, read(value)) or ["No answer"])))
    facts = {
        **_step(attempt),
        "answer_ids": answer_ids,
        "shown_ids": shown_ids,
        "display_digest": signoffs.checksum_of(_json(answers)),
    }
    boundary = salted_hmac(
        "approvals.signing",
        _json(
            [
                actor.pk,
                actor.username,
                signoffs.name_of(actor),
                signoffs.roles_label(actor),
                ticket.revision,
                facts,
            ]
        ),
        algorithm="sha256",
    ).hexdigest()
    return Preview(boundary, tuple(answers), shown_ids != answer_ids), facts


def preview(actor, attempt):
    """Within the caller's authorized reading of this staff decision."""
    return _read(actor, attempt)[0]


def _meaning(outcome):
    return SignOffMeaning.REJECTED if outcome == Outcome.DECLINED else SignOffMeaning.APPROVED


def sign_locked(*, actor, attempt, outcome, reason, shown_digest, proof, request_ref):
    """The caller holds actor, ticket and current attempt. Never wait for form setup here."""
    ticket = attempt.ticket
    filled = ticket.filled_form
    try:
        share_lock(RequestTemplate, [filled.template_id], nowait=True)
        share_lock(
            TemplateField,
            filled.values.filter(superseded_at=None).values_list("field_id", flat=True),
            nowait=True,
        )
    except OperationalError as exc:
        if is_lock_unavailable(exc):
            raise ValidationError("Form settings are changing. Reload and try again.") from exc
        raise

    shown, facts = _read(actor, attempt)
    if not constant_time_compare(shown.boundary, shown_digest) or (
        proof is not None
        and not constant_time_compare(shown.boundary, getattr(proof, "history_boundary", ""))
    ):
        raise ValidationError("Review the current answers and step before signing.")
    # Earlier contributions still count if a later author corrected or cleared the answer.
    contributors = set(filled.values.order_by().values_list("entered_by_id", flat=True))
    contributors.add(ticket.created_by_id)
    signature = signoffs.sign(
        signer=actor,
        meaning=_meaning(outcome),
        record_type=RECORD,
        record_id=attempt.pk,
        facts={**facts, "outcome": outcome, "reason_digest": signoffs.checksum_of(reason)},
        kind=KIND,
        record_revision=ticket.revision,
        contributors=contributors,
        proof=proof,
        request_ref=request_ref,
    )
    return signature, facts["answer_ids"]


def _verified_ids(end):
    """Verify the link against the pinned decision, independent of later edits or key rotation."""
    signature = end.sign_off
    attempt = end.attempt
    if not (
        signature
        and signature.version == 2
        and signature.kind == KIND
        and signature.record_type == RECORD
        and signature.record_id == attempt.pk
        and signature.record_revision == end.ticket_revision - 1
        and signature.signed_by_id == end.actor_id
        and end.outcome in HUMAN
        and signature.meaning == _meaning(end.outcome)
        and not end.received_from
        and not end.received_via
        and attempt.state == State.WAITING
        and attempt.slot.require_signature
        and attempt.slot.ticket_id == attempt.ticket_id
        and not attempt.slot.client_approval
        and signoffs.intact(signature)
    ):
        return None
    facts = signoffs.signed(signature).get("record")
    if not isinstance(facts, dict):
        return None
    shown = facts.get("shown_ids")
    digest = facts.get("display_digest")
    if not (
        isinstance(digest, str)
        and re.fullmatch("[0-9a-f]{64}", digest)
        and isinstance(shown, list)
        and all(type(pk) is int for pk in shown)
    ):
        return None
    selected = set(shown)
    expected = {
        **_step(attempt),
        "answer_ids": end.answer_ids,
        "shown_ids": [pk for pk in end.answer_ids if pk in selected],
        "display_digest": digest,
        "outcome": end.outcome,
        "reason_digest": signoffs.checksum_of(end.reason),
    }
    # Compare JSON types too. A boolean or float is never a row ID.
    return tuple(shown) if _json(facts) == _json(expected) else None


def shown_ids(end):
    """A later reclassification cannot add to what this signer was shown."""
    try:
        return _verified_ids(end)
    except ObjectDoesNotExist, RecursionError:
        return None


def intact(end):
    return shown_ids(end) is not None
