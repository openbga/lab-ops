"""Attributed aggregate revisions for explicitly registered quality services.

The module owns the locks, the allowlist of stored fields, and the read policy.
track() captures the locked state. Only events and signatures actually persisted
by this service and belonging to that aggregate may enter its next revision.
"""

import hashlib
import json
from collections import deque
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from functools import wraps
from importlib import import_module

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.http import Http404
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import RecordRevision

EXPORT_REFUSAL = "A signature could not be verified. Export was refused."

_MODULES = {
    "agreements.history": ("agreement",),
    "agreements.supplier_history": ("supplier",),
    "continuity.history": ("disruption", "continuity-exercise"),
    "equipment.history": ("equipment",),
    "checklists.history": ("checklist_template", "checklist_run"),
    "checklists.onboarding.history": ("client_onboarding",),
    "nonconformance.indicator_history": ("indicator", "indicator_value", "indicator_review"),
    "nonconformance.proficiency_history": ("proficiency",),
    "nonconformance.risk_history": ("service-risk",),
    "nonconformance.record_history": ("nc", "capa", "capa-settings", "trend-rule", "trend"),
    "internal_audits.assessment_history": ("external-assessment",),
    "internal_audits.record_history": ("audit", "programme", "audit-settings"),
    "management_reviews.history": ("management_review", "management_action"),
    "documents.changes.history": ("change_control",),
    "documents.record_history": ("document", "document-reading"),
    "labeval.record_history": ("eval", "eval-risk"),
    "training.declarations.history": ("staff_declaration",),
    "training.personnel.history": ("personnel_file", "personnel_credential"),
    "request_forms.record_history": ("ticket-form",),
    "core.settings_history": ("signing-policy", "change-reason"),
}
_MODULE = {family: name for name, families in _MODULES.items() for family in families}

_SIGNING = {
    "checklist_run": "checklist_run",
    "nc_closing": "nc",
    "capa_plan": "capa",
    "capa_closing": "capa",
    "capa_verification": "capa",
    "proficiency_analyst": "proficiency",
    "proficiency_director": "proficiency",
    "audit_report": "audit",
    "audit_acknowledgement": "audit",
    "audit_programme": "programme",
    "change_approval": "change_control",
    "document_approval": "document",
    "document_review": "document",
    "document_reading": "document-reading",
    "staff_declaration": "staff_declaration",
    "eval_plan": "eval",
    "eval_release": "eval",
    "eval_review": "eval",
}


@dataclass(frozen=True)
class Subject:
    record: object
    title: str
    url: str


@dataclass(frozen=True)
class Adapter:
    label: str
    authorize: Callable
    fields: Callable | None = None
    events: Callable | None = None
    signatures: Callable | None = None
    project: Callable | None = None
    legacy_fields: Callable | None = None
    legacy_reason: Callable | None = None
    visible_event: Callable | None = None
    read: Callable | None = None
    signature_intact: Callable | None = None


def locked(queryset):
    """A page already in one_reading uses its snapshot instead of taking write locks."""
    from .concurrency import _IN_OWN_READING

    if _IN_OWN_READING.get():
        return queryset
    return queryset.select_for_update(of=("self",))


def owner_module(family):
    """Optional module whose access gate applies before resolving the shared view."""
    app = _MODULE.get(family, "").partition(".")[0]
    modules = {
        "agreements",
        "checklists",
        "nonconformance",
        "internal_audits",
        "labeval",
        "continuity",
        "documents",
        "equipment",
        "management_reviews",
        "training",
    }
    return app if app in modules else None


def _adapter(family):
    if family not in _MODULE:
        raise Http404
    adapter = import_module(_MODULE[family]).ADAPTERS.get(family)
    if adapter is None:
        raise Http404
    return adapter


def _display(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (Decimal, str, int)):
        return str(value)
    raise TypeError("A history field needs an explicit scalar display value.")


def _fields(values):
    return {key: _display(value) for key, value in values.items()}


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _rows(family, pk):
    return RecordRevision.objects.filter(family=family, record_id=pk).order_by("number")


def _events(adapter, record):
    return adapter.events(record).exclude(action="record_history.exported")


def _boundary(family, pk, values, last, events, signatures, hidden):
    # Include the legacy tail and current state, including the first edit of old records.
    message = _digest(
        (
            family,
            pk,
            values,
            last,
            sorted(str(i) for i in events),
            sorted(set(signatures)),
            sorted(str(i) for i in hidden),
        )
    )
    return salted_hmac("core.record-history", message, algorithm="sha256").hexdigest()


@dataclass
class _Root:
    record: object
    before: dict
    created: bool
    reason: str


@dataclass
class _Mutation:
    roots: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    signatures: list = field(default_factory=list)
    proof: object = None
    actor: object = None
    checked: bool = False


_mutation = ContextVar("history_mutation", default=None)
_reason = ContextVar("history_reason", default="")
_propagate = ContextVar("propagate_reason", default=False)


def _audit_reason():
    return _reason.get() if _propagate.get() else ""


def _event(event):
    if change := _mutation.get():
        change.events.append((event, _reason.get()))


def _signature(signature):
    if change := _mutation.get():
        change.signatures.append(signature.pk)


def require_boundary(family, pk, token):
    """Check the displayed boundary under the aggregate lock, before any writes."""
    change = _mutation.get()
    root = change.roots.get((family, pk)) if change else None
    if root and token:
        adapter = _adapter(family)
        signatures = (
            adapter.signatures(root.record).values_list("pk", flat=True)
            if adapter.signatures
            else ()
        )
        events = _events(adapter, root.record)
        hidden = set()
        if adapter.visible_event:
            # Authorization also prepares the reader's per-link visibility on the root.
            subject = adapter.authorize(change.actor, pk)
            hidden = {
                e.pk for e in events if not adapter.visible_event(change.actor, subject.record, e)
            }
        current = _boundary(
            family,
            pk,
            root.before,
            _rows(family, pk).values_list("pk", flat=True).last(),
            events.values_list("pk", flat=True).distinct(),
            signatures,
            hidden,
        )
        if constant_time_compare(token, current):
            return
    raise ValidationError("The record history changed. Reload the page before signing.")


def track(family, record, *, created=False):
    """Called by the owning service after locking an existing root or creating one."""
    change = _mutation.get()
    if change is None:
        return
    key = (family, record.pk)
    if key not in change.roots:
        before = {} if created else _fields(_adapter(family).fields(record))
        change.roots[key] = _Root(record, before, created, _reason.get())
    if (
        change.proof
        and family == _SIGNING.get(getattr(change.proof, "kind", None))
        and not change.checked
    ):
        require_boundary(family, record.pk, getattr(change.proof, "history_boundary", ""))
        change.checked = True


def _append(family, pk, root, change):
    from . import signoffs

    adapter = _adapter(family)
    record = type(root.record)._base_manager.get(pk=pk)
    after = _fields(adapter.fields(record))
    matched = set(
        _events(adapter, record)
        .filter(pk__in=[e.pk for e, _ in change.events])
        .values_list("pk", flat=True)
    )
    events = [e for e, _ in change.events if e.pk in matched]
    signed = []
    if adapter.signatures and change.signatures:
        signed = list(
            adapter.signatures(record)
            .filter(pk__in=change.signatures)
            .order_by("pk")
            .values_list("pk", flat=True)
            .distinct()
        )
    if not events:
        if root.created or root.before != after or signed:
            raise RuntimeError(f"No change event for {family} {pk}.")
        return []
    first = events[0]
    if any(e.actor_id != first.actor_id for e in events):
        raise RuntimeError("A revision cannot contain changes by different people.")
    reason = root.reason or next(
        (
            r or e.reason.strip()
            for e, r in change.events
            if e.pk in matched and (r or e.reason.strip())
        ),
        "",
    )
    if not reason and not root.created:
        raise ValidationError({"reason": "Enter a reason for the change."})
    previous = _rows(family, pk).only("number", "fingerprint").last()
    if previous and root.created:
        raise RuntimeError("The record already has history.")
    baseline = None
    if not root.created and (not previous or previous.fingerprint != _digest(root.before)):
        baseline = root.before
    RecordRevision.objects.create(
        family=family,
        record_id=pk,
        number=previous.number + 1 if previous else 1,
        event_ids=[e.pk for e in events],
        signature_ids=signed,
        actor_name=signoffs.name_of(first.actor),
        reason=reason,
        baseline=baseline,
        delta={
            key: [root.before.get(key), after.get(key)]
            for key in root.before.keys() | after.keys()
            if root.before.get(key) != after.get(key)
        },
        fingerprint=_digest(after),
    )
    return signed


def change(service=None, *, reason_field="reason", automatic_reason="", propagate_reason=False):
    """Group a service and its nested calls in the same domain transaction."""

    def decorate(function):
        @wraps(function)
        def run(*args, **kwargs):
            if not connection.in_atomic_block:
                raise RuntimeError("Record history must share the domain transaction.")
            reason = kwargs.get(reason_field)
            if isinstance(reason, str):
                reason = reason.strip()
            if reason:
                from .change_reasons import resolve_reason

                reason = kwargs[reason_field] = resolve_reason(reason)
            outer = _mutation.get()
            proof = kwargs.get("proof")
            actor = kwargs.get("actor") or getattr(getattr(proof, "request", None), "user", None)
            change = outer or _Mutation(proof=proof, actor=actor)
            scope = _mutation.set(change)
            text = _reason.set(reason or automatic_reason or _reason.get())
            propagate = _propagate.set(propagate_reason)
            try:
                result = function(*args, **kwargs)
                if not outer:
                    if change.events and not change.roots:
                        raise RuntimeError("Change event without a tracked record.")
                    if change.proof and change.proof.kind in _SIGNING and not change.checked:
                        raise ValidationError("Reload the record history before signing.")
                    linked = set()
                    for (family, pk), root in change.roots.items():
                        linked.update(_append(family, pk, root, change))
                    if set(change.signatures) - linked:
                        raise RuntimeError("Signature without a matching revision.")
                return result
            finally:
                _propagate.reset(propagate)
                _reason.reset(text)
                _mutation.reset(scope)

        run.records_history = True
        return run

    return decorate if service is None else decorate(service)


@dataclass(frozen=True)
class Signature:
    id: int
    name: str
    username: str
    roles: str
    meaning: str
    kind: str
    at: datetime
    checksum: str
    intact: bool
    action: str = ""

    @classmethod
    def from_row(cls, row, *, intact, action=""):
        return cls(
            id=row.pk,
            name=row.signer_name,
            username=row.signer_username,
            roles=row.signer_roles,
            meaning=row.get_meaning_display(),
            kind=row.kind,
            at=row.signed_at,
            checksum=row.checksum,
            intact=intact,
            action=action,
        )


@dataclass(frozen=True)
class Change:
    field: str
    before: str | None
    after: str | None


def diff(before, after, *, all_fields=False):
    return tuple(
        Change(label, before.get(label), after.get(label))
        for label in sorted(before.keys() | after.keys())
        if all_fields or before.get(label) != after.get(label)
    )


@dataclass(frozen=True)
class Entry:
    number: int | None
    action: str
    actor: str
    at: datetime
    reason: str
    changes: tuple[Change, ...]
    signatures: tuple[Signature, ...]
    event_ids: tuple[str, ...]
    partial: bool


@dataclass(frozen=True)
class History:
    family: str
    pk: int
    label: str
    title: str
    url: str
    entries: tuple[Entry, ...]
    signatures: tuple[Signature, ...]
    since: tuple[Entry, ...]
    boundary: str
    incomplete: bool
    current: tuple[Change, ...]
    signed_boundary: Signature | None
    _baselines: dict = field(default_factory=dict, repr=False)
    missing_signature: bool = False

    @property
    def revisions(self):
        return tuple(e for e in self.entries if e.number is not None)

    @property
    def export_blocked(self):
        return self.missing_signature or any(not signature.intact for signature in self.signatures)

    @property
    def signature_rows(self):
        from .signing_policy import KIND_LABELS

        revision_by_signature = {
            signature.id: entry.number for entry in self.revisions for signature in entry.signatures
        }
        return [
            (
                signature,
                revision_by_signature.get(signature.id),
                " · ".join(filter(None, (KIND_LABELS.get(signature.kind), signature.action))),
            )
            for signature in self.signatures
        ]

    def _state(self, number):
        values = {}
        for entry in self.revisions:
            if entry.number in self._baselines:
                values = self._baselines[entry.number].copy()
            for item in entry.changes:
                if item.after is None:
                    values.pop(item.field, None)
                else:
                    values[item.field] = item.after
            if entry.number == number:
                return values
        raise Http404

    def compare(self, left, right):
        return diff(self._state(left), self._state(right), all_fields=True)


def _action(events):
    labels = dict.fromkeys(
        e.action.rsplit(".", 1)[-1].replace("_", " ").capitalize() for e in events
    )
    return ", ".join(labels)


def _legacy(adapter, actor, record, event):
    from . import signoffs

    changes = ()
    if adapter.legacy_fields:
        before, after = adapter.legacy_fields(actor, record, event)
        changes = diff(_fields(before), _fields(after))
    reason = adapter.legacy_reason(actor, record, event) if adapter.legacy_reason else ""
    return Entry(
        None,
        _action([event]),
        signoffs.name_of(event.actor),
        event.occurred_at,
        reason,
        changes,
        (),
        (str(event.pk),),
        True,
    )


def _signatures(adapter, record):
    from . import signoffs

    if not adapter.signatures:
        return {}
    return {
        row.pk: Signature.from_row(
            row,
            intact=signoffs.intact(row)
            and (adapter.signature_intact is None or adapter.signature_intact(record, row)),
        )
        for row in adapter.signatures(record).order_by("signed_at", "pk")
    }


def read_history(actor, family, pk, *, kinds=None):
    return read_subject_history(actor, family, pk, kinds=kinds)[1]


@transaction.atomic
def read_subject_history(actor, family, pk, *, kinds=None):
    """Return only the current reader's authorized values, including in comparisons."""
    if type(pk) is not int or not 0 < pk < 2**63:
        raise Http404
    adapter = _adapter(family)
    subject = adapter.authorize(actor, pk)
    record = subject.record
    if record.pk != pk:
        raise Http404

    if adapter.read:
        return subject, adapter.read(actor, subject, kinds=kinds)

    def visible(values):
        if adapter.project is None:
            return values.copy()
        return _fields(adapter.project(actor, record, values.copy()))

    rows = list(_rows(family, pk))
    events = {
        e.pk: e
        for e in _events(adapter, record).select_related("actor").order_by("occurred_at", "pk")
    }
    hidden = {
        key
        for key, event in events.items()
        if adapter.visible_event and not adapter.visible_event(actor, record, event)
    }
    signatures = _signatures(adapter, record)
    current = _fields(adapter.fields(record))
    indexed = {key for row in rows for key in row.event_ids}
    # A previous writer finishing during rollout can leave an unindexed event
    # even after a signature. Preserve the index order and include such a change
    # in the next signing preview. Unknown ties stay after the signed change.
    sparse = deque(
        _legacy(adapter, actor, record, event)
        for key, event in events.items()
        if key not in indexed and key not in hidden
    )
    entries = []
    incomplete = bool(sparse) or not rows
    baselines = {}
    values = {}
    before = {}
    start, signed = 0, None
    missing_signature = False
    for row in rows:
        if row.baseline is not None:
            incomplete = True
            values = row.baseline.copy()
            before = baselines[row.number] = visible(values)
        for label, (_, value) in row.delta.items():
            if value is None:
                values.pop(label, None)
            else:
                values[label] = value
        changes = [events[key] for key in row.event_ids if key in events]
        if not changes:
            # The adapter must keep its event scope stable over retired children.
            raise Http404
        changes = [e for e in changes if e.pk not in hidden]
        if not changes:
            continue
        while sparse and sparse[0].at < changes[0].occurred_at:
            entries.append(sparse.popleft())
        linked = tuple(signatures[key] for key in row.signature_ids if key in signatures)
        missing_signature |= len(linked) != len(row.signature_ids)
        after = visible(values)
        partial = len(changes) != len(row.event_ids) or len(linked) != len(row.signature_ids)
        incomplete |= partial
        entries.append(
            Entry(
                row.number,
                _action(changes),
                row.actor_name,
                changes[0].occurred_at,
                "" if partial else row.reason,
                diff(before, after),
                linked,
                tuple(str(e.pk) for e in changes),
                partial,
            )
        )
        before = after
        for signature in linked:
            if signature.intact and (kinds is None or signature.kind in kinds):
                start, signed = len(entries), signature

    entries.extend(sparse)
    incomplete |= values != current
    return subject, History(
        family,
        pk,
        adapter.label,
        subject.title,
        subject.url,
        tuple(entries),
        tuple(signatures.values()),
        tuple(entries[start:]),
        _boundary(family, pk, current, rows[-1].pk if rows else None, events, signatures, hidden),
        incomplete,
        diff({}, visible(current)),
        signed,
        baselines,
        missing_signature,
    )
