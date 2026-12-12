"""Changes to controlled documents (docs/product.md "Controlled documents").

Who. Supervisors (the admin role included) manage documents: they add one, edit its title,
owner team and laboratory, upload a version, send it for approval, set its effective date,
withdraw an unused version and retire a document. A version is approved by an account with a
laboratory role that holds the capability for the document's type ("Can approve procedures" and
the others, accounts.roles). They can instead sign a return with a reason. By default neither
the document's author nor the version's uploader can sign that decision.

How. Every change runs in one transaction that holds the acting account first
(accounts.acting.hold_actor) and decides from the account as it is held, then takes the module's
switch shared (core.modules.lock_enabled) and locks the document's row. It is refused when the
document's revision is not the one the form showed (every change to a document or its versions
advances it), and is audited with the values before and after. File names never reach an audit
event.

Signing. Approvals and returns sign the document's number, title, type and laboratory, the version's
label and change summary, reading decision and file checksum, size and type. A return includes
its reason and ends the version in review, keeping it alongside other withdrawn versions.

Reading. The supervisor who uploads a version records whether people need to read it: yes unless
they say otherwise, as for a corrected spelling or layout. It is set once, shown to the approver
and signed with the version.

Dates. A version takes effect on a day the manager sets after approval, today or later, by the
deployment's calendar; the version in effect before it is retired that day. A document is
retired from a day set the same way. Both are set once. Statuses follow from the dates
(models.Version.status), so nothing has to run on the day. Setting the effective date asks the
people the document is assigned to for reading to read the version from that day
(documents.reading).

Periodic review. A supervisor sets how often the version in effect is reviewed (1 to
REVIEW_MONTHS_MOST months, or none, the default), with a reason. An approver of the document's
type reviews the version in effect at any time while the document is not retired or being
retired, signing with the meaning Reviewed: no change needed, which
moves the next review to the review period after that day, or revision needed, with a note of what
needs to change, which marks the document until a new version takes effect (a supervisor uploads
it as a draft). The next review is worked out on each reading (selectors.with_review): the review
period after the version took effect or after its last review that found no change needed,
whichever is later.
"""

import calendar
import contextvars
import hashlib
import json
import re
from contextlib import contextmanager
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.roles import ROLES, has_capability, has_role
from attachments import scanning
from attachments.inspection import Inspected, inspect_bytes
from core import history, signing_policy, signoffs
from core.audit import record_event
from core.models import SignOffMeaning
from core.modules import lock_enabled
from core.signing import signing_attempt
from locations import quality
from teams.models import Team

from .models import (
    APPROVER_CAPABILITIES,
    OPEN_STATES,
    REVIEW_MONTHS_MOST,
    Document,
    DocumentType,
    Review,
    ReviewOutcome,
    Version,
    VersionFile,
    VersionState,
)

MODULE = "documents"
MANAGER_ROLES = ("supervisor",)  # the admin role does a supervisor's work too
SIGNED_RECORD = "documents.version"
# How far ahead an effective or retirement date may be set, in days.
MOST_DAYS_AHEAD = 366
TEXT_LIMIT = 2000
NUMBER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._ -]{0,38}[A-Za-z0-9])?$")
LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._ -]{0,18}[A-Za-z0-9])?$")

MANAGE_REFUSAL = "Supervisors manage controlled documents."
APPROVE_REFUSAL = "This needs an explicit permission: {capability}."
STALE = (
    "This document changed after you opened this page. Your input has been kept: read the "
    "document as it now stands, then try again."
)
PASSWORD_CHANGED = (
    "Your password changed while this page was open. Enter your password again to sign."
)
RETIRED = "This document is retired: it takes no new version."
OPEN_VERSION = (
    "This document already has a version on its way. Withdraw it, or let it take effect, before "
    "adding another."
)
SCHEDULED_VERSION = (
    "Version {label} of this document takes effect on {day}: add another version or retire the "
    "document from that day on."
)
NOT_FOUND = "No such version of this document."
# How many days ahead a review falling due counts as due (the list's Review due view).
REVIEW_DUE_DAYS = 30
REVIEW_RETIRED = "This document is retired or being retired: it is not reviewed."
REVIEW_NOT_IN_EFFECT = "Only the version in effect is reviewed."
PERIOD_RETIRED = "This document is retired or being retired: its review period is not changed."
SHOWN_CHANGED = (
    "What this page shows changed after you opened it, your name included. Your input has been "
    "kept: read it as it now stands, then sign again."
)


_reading_day = contextvars.ContextVar("documents_reading_day", default=None)


def laboratory_today():
    """Today in the laboratory's time zone (settings.TIME_ZONE), whatever zone a caller has
    activated: effective, retirement and review days count the laboratory's days. Inside
    one_day(), the day that reading started on."""
    day = _reading_day.get()
    if day is not None:
        return day
    with timezone.override(timezone.get_default_timezone()):
        return timezone.localdate()


def day_of(moment):
    """The laboratory's day of an aware `moment`."""
    return timezone.localdate(moment, timezone.get_default_timezone())


@contextmanager
def one_day(day=None):
    """Draw a page on one laboratory day: every laboratory_today() inside answers the day it
    started on (or `day`, the laboratory's day of a moment the caller read first), so a page
    drawn across midnight never pairs the facts of two days (the versions in effect, the next
    review, what its forms post). Changes never run inside it: each decides on the day it
    reads."""
    token = _reading_day.set(day or laboratory_today())
    try:
        yield
    finally:
        _reading_day.reset(token)


def _signer_now(signer):
    """The signer read again once the document and the version are locked: a change of their
    name committed while the signing waited for them is the name compared with what the form
    showed and the name signed."""
    from accounts.models import User

    return User.objects.get(pk=signer.pk)


# ------------------------------------------------------------------------------ who


def may_manage(user):
    return has_role(user, *MANAGER_ROLES)


def capability_for(doc_type):
    return APPROVER_CAPABILITIES[DocumentType(doc_type)]


def may_approve(user, doc_type):
    """An active staff account with a laboratory role that holds the capability for this type of
    document, directly (while the grant has not ended) or through a group."""
    return has_role(user, *ROLES) and has_capability(user, capability_for(doc_type))


def approvable_types(user, capabilities=None):
    """The types of document `user` may approve (`capabilities` as accounts.roles.
    roles_and_capabilities reads them, when the caller has them)."""
    if not has_role(user, *ROLES):
        return set()
    if capabilities is None:
        return {kind for kind in DocumentType.values if has_capability(user, capability_for(kind))}
    return {kind for kind in DocumentType.values if capability_for(kind) in capabilities}


def _manager(actor):
    """The acting account as held for this change (hold_actor, before anything else), if it
    manages documents."""
    current = hold_actor(actor)
    if current is None or not may_manage(current):
        raise PermissionDenied(MANAGE_REFUSAL)
    return current


def _approval_refusal(doc_type):
    from accounts.roles import CAPABILITIES

    return APPROVE_REFUSAL.format(capability=CAPABILITIES[capability_for(doc_type)])


# ------------------------------------------------------------------------------ checks


def _text(value, field_name, label, limit, required=True):
    value = (value or "").strip()
    if required and not value:
        raise ValidationError({field_name: f"{label} is required."})
    if len(value) > limit:
        raise ValidationError({field_name: f"{label} takes at most {limit:,} characters."})
    return value


def clean_number(value):
    value = " ".join((value or "").split())
    if not value:
        raise ValidationError({"number": "Give the document's number."})
    if not NUMBER.match(value):
        raise ValidationError(
            {
                "number": "Use up to 40 letters, digits, spaces, dots, hyphens and underscores, "
                "starting and ending with a letter or digit."
            }
        )
    return value


def clean_label(value):
    value = " ".join((value or "").split())
    if not value:
        raise ValidationError({"label": "Give the version as the document names it."})
    if not LABEL.match(value):
        raise ValidationError(
            {
                "label": "Use up to 20 letters, digits, spaces, dots, hyphens and underscores, "
                "starting and ending with a letter or digit."
            }
        )
    return value


def _team(team):
    pk = getattr(team, "pk", team)
    found = Team.objects.filter(pk=pk, is_active=True).first() if pk is not None else None
    if found is None:
        raise ValidationError({"owner_team": "Choose an active team."})
    return found


def check_day(day, field_name, today=None):
    """A day from today to MOST_DAYS_AHEAD days ahead (the deployment's calendar)."""
    today = today or laboratory_today()
    if day is None:
        raise ValidationError({field_name: "Choose a day."})
    if day < today:
        raise ValidationError({field_name: "Choose today or a later day."})
    if day > today + timedelta(days=MOST_DAYS_AHEAD):
        raise ValidationError(
            {field_name: f"Choose a day at most {MOST_DAYS_AHEAD} days from today."}
        )
    return day


def _locked(document):
    """The document's row, locked for this change (404 when it does not exist)."""
    pk = getattr(document, "pk", document)
    locked = Document.objects.select_for_update().filter(pk=pk).first() if pk else None
    if locked is None:
        raise Http404("No such document.")
    history.track("document", locked)
    return locked


def _check_revision(document, expected_revision):
    if expected_revision is None or document.revision != expected_revision:
        raise ValidationError(STALE)


def _version(document, version_id):
    found = (
        Version.objects.select_for_update().filter(document=document, pk=version_id).first()
        if version_id
        else None
    )
    if found is None:
        raise Http404(NOT_FOUND)
    return found


def open_version(document, today=None):
    """The version of `document` on its way, if any: a draft, one in review, one approved without
    an effective date, or one effective from a later day."""
    today = today or laboratory_today()
    return (
        Version.objects.filter(document=document)
        .filter(
            Q(state__in=OPEN_STATES)
            | Q(state=VersionState.APPROVED, effective_from__isnull=True)
            | Q(state=VersionState.APPROVED, effective_from__gt=today)
        )
        .order_by("-pk")
        .first()
    )


def waiting_message(version):
    """Why nothing new can start while `version` is on its way."""
    if version.effective_from is not None:
        return SCHEDULED_VERSION.format(label=version.label, day=version.effective_from.isoformat())
    return OPEN_VERSION


def unretired_version(document):
    """The version in effect or due to take effect that has no retirement date yet (at most one,
    constraint document_one_unretired_version)."""
    return Version.objects.filter(
        document=document, effective_from__isnull=False, retired_on__isnull=True
    ).first()


def _advance(document):
    document.revision += 1
    document.save(update_fields=["revision"])


def _document_payload(document):
    return {
        "number": document.number,
        "title": document.title,
        "doc_type": document.doc_type,
        "laboratory": document.laboratory_id,
        "laboratory_name": document.laboratory_label,
        "owner_team": document.owner_team_id,
        # As named at the change: the history shows it, whatever the team is called later.
        "owner_team_name": document.owner_team.name,
    }


def _version_payload(version):
    return {
        "document": version.document_id,
        "version": version.pk,
        "label": version.label,
        "state": version.state,
        "size": version.size,
        "content_type": version.content_type,
        "sha256": version.sha256,
    }


# ------------------------------------------------------------------------------ documents


@transaction.atomic
@history.change
def create_document(*, actor, number, title, doc_type, owner_team, laboratory=None):
    current = _manager(actor)
    lock_enabled(MODULE)
    number = clean_number(number)
    title = _text(title, "title", "A title", 200)
    if doc_type not in DocumentType.values:
        raise ValidationError({"doc_type": "Choose the type."})
    team = _team(owner_team)
    laboratory = quality.resolve_laboratory(laboratory)
    if Document.objects.filter(number__iexact=number).exists():
        raise ValidationError({"number": "Another document has this number."})
    try:
        with transaction.atomic():
            document = Document.objects.create(
                number=number,
                title=title,
                doc_type=doc_type,
                owner_team=team,
                laboratory=laboratory,
                created_by=current,
            )
    except IntegrityError as error:  # the same number added at the same moment
        raise ValidationError({"number": "Another document has this number."}) from error
    history.track("document", document, created=True)
    record_event(
        actor=current, action="document.created", obj=document, after=_document_payload(document)
    )
    return document


def laboratory_refusal(document):
    """The same document lock serializes assignment, retirement and signed decisions."""
    if document.retired_on:
        return "The performing laboratory cannot change once retirement is set."
    if (
        Version.objects.filter(document=document)
        .filter(Q(approval__isnull=False) | Q(rejection__isnull=False))
        .exists()
    ):
        return "The performing laboratory cannot change after a signed approval or return."
    if document.reading_assignments.filter(removed_at__isnull=True).exists():
        return "Remove the reading assignments before changing the performing laboratory."
    return ""


@transaction.atomic
@history.change
def edit_document(
    *,
    actor,
    document,
    title,
    owner_team,
    expected_revision,
    reason="",
    laboratory=quality.UNCHANGED,
):
    """Change the title, owner team or performing laboratory. Returns (document, changed)."""
    current = _manager(actor)
    lock_enabled(MODULE)
    document = _locked(document)
    _check_revision(document, expected_revision)
    title = _text(title, "title", "A title", 200)
    team = (
        document.owner_team
        if getattr(owner_team, "pk", owner_team) == document.owner_team_id
        else _team(owner_team)
    )
    laboratory = quality.resolve_laboratory(laboratory, current_id=document.laboratory_id)
    if getattr(laboratory, "pk", None) != document.laboratory_id:
        if refusal := laboratory_refusal(document):
            raise ValidationError({"laboratory": refusal})
    elif title == document.title and team.pk == document.owner_team_id:
        return document, False
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    # Both teams' names from one statement, so the event never pairs names from two moments.
    names = dict(
        Team.objects.filter(pk__in=[document.owner_team_id, team.pk]).values_list("pk", "name")
    )
    before = {**_document_payload(document), "owner_team_name": names.get(document.owner_team_id)}
    document.title = title
    document.owner_team = team
    document.laboratory = laboratory
    document.revision += 1
    document.save(update_fields=["title", "owner_team", "laboratory", "revision"])
    record_event(
        actor=current,
        action="document.edited",
        obj=document,
        before=before,
        after={**_document_payload(document), "owner_team_name": names.get(team.pk)},
        reason=reason,
    )
    return document, True


@transaction.atomic
@history.change
def retire_document(*, actor, document, retired_on, reason, expected_revision):
    """Retire the document from `retired_on` (today or later), with a reason: its version in
    effect is retired that day. Refused while a version is on its way."""
    current = _manager(actor)
    lock_enabled(MODULE)
    document = _locked(document)
    _check_revision(document, expected_revision)
    today = laboratory_today()
    if document.retired_on is not None:
        raise ValidationError("This document is already retired.")
    check_day(retired_on, "retired_on", today)
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    on_way = open_version(document, today)
    if on_way is not None:
        if on_way.effective_from is not None:
            raise ValidationError(waiting_message(on_way))
        raise ValidationError(
            "This document has a version on its way. Withdraw it, or let it take effect, before "
            "retiring the document."
        )
    in_effect = unretired_version(document)
    if in_effect is not None:
        in_effect.retired_on = retired_on
        in_effect.save(update_fields=["retired_on"])
    document.retired_on = retired_on
    document.retired_by = current
    document.retirement_reason = reason
    document.revision += 1
    document.save(update_fields=["retired_on", "retired_by", "retirement_reason", "revision"])
    record_event(
        actor=current,
        action="document.retired",
        obj=document,
        before={"retired_on": None},
        after={
            "retired_on": retired_on.isoformat(),
            "version": in_effect.pk if in_effect else None,
        },
        reason=reason,
    )
    return document


# ------------------------------------------------------------------------------ versions


@transaction.atomic
@history.change
def add_version(
    *, actor, document, label, change_summary, upload, expected_revision, needs_reading=True
):
    """Upload a version as a draft. `upload` is an attachments.inspection.Inspected; its bytes
    are inspected again here and the result is what is stored. `needs_reading` records whether
    people need to read the version (yes unless the supervisor says otherwise); it is set once."""
    current = _manager(actor)
    lock_enabled(MODULE)
    document = _locked(document)
    _check_revision(document, expected_revision)
    today = laboratory_today()
    if document.retired_on is not None:
        raise ValidationError(RETIRED)
    on_way = open_version(document, today)
    if on_way is not None:
        raise ValidationError(waiting_message(on_way))
    label = clean_label(label)
    change_summary = _text(change_summary, "change_summary", "A change summary", TEXT_LIMIT)
    if not isinstance(needs_reading, bool):
        raise ValidationError({"needs_reading": "Choose whether people need to read it."})
    if not isinstance(upload, Inspected):
        raise TypeError("Pass the file through attachments.inspection first.")
    upload = inspect_bytes(upload.name, bytes(upload.data))
    taken = (
        Version.objects.filter(document=document, label__iexact=label)
        .exclude(state=VersionState.WITHDRAWN)
        .exists()
    )
    if taken:
        raise ValidationError({"label": "Another version of this document has this label."})
    version = Version.objects.create(
        document=document,
        label=label,
        change_summary=change_summary,
        original_name=upload.name,
        extension=upload.extension,
        content_type=upload.content_type,
        size=upload.size,
        sha256=upload.sha256,
        needs_reading=needs_reading,
        created_by=current,
    )
    VersionFile.objects.create(version=version, data=upload.data)
    scanning.register(version)
    _advance(document)
    record_event(
        actor=current,
        action="document.version_added",
        obj=document,
        after={**_version_payload(version), "needs_reading": needs_reading},
        reason=change_summary,
    )
    return version


@transaction.atomic
@history.change
def submit_version(*, actor, document, version_id, expected_revision, reason=""):
    """Send a draft for approval."""
    current = _manager(actor)
    lock_enabled(MODULE)
    document = _locked(document)
    _check_revision(document, expected_revision)
    version = _version(document, version_id)
    if version.state != VersionState.DRAFT:
        raise ValidationError("Only a draft is sent for approval.")
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    version.state = VersionState.IN_REVIEW
    version.submitted_by = current
    version.submitted_at = timezone.now()
    version.save(update_fields=["state", "submitted_by", "submitted_at"])
    _advance(document)
    record_event(
        actor=current,
        action="document.version_submitted",
        obj=document,
        before={"version": version.pk, "state": VersionState.DRAFT},
        after=_version_payload(version),
        reason=reason,
    )
    return version


def digest_shown(facts, signer):
    """A checksum of what a signing form shows: the facts it signs and the signer's id and name
    (a person's name can change without the document), so the service can refuse a signing whose
    form showed something else."""
    shown = {"facts": facts, "signer": {"id": signer.pk, "name": signoffs.name_of(signer)}}
    content = json.dumps(shown, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def _check_shown(shown_digest, facts, signer, *, proof):
    """Refuse a signing whose form showed other facts or another name for the signer than
    `signer` as held now. Only a direct service call can omit a displayed digest."""
    if (proof is not None or shown_digest is not None) and shown_digest != digest_shown(
        facts, signer
    ):
        raise ValidationError(SHOWN_CHANGED)


def document_facts(document):
    return {
        "id": document.pk,
        "number": document.number,
        "title": document.title,
        "type": document.doc_type,
        "laboratory_id": document.laboratory_id,
    }


def signed_facts(document, version):
    """What an approver signs: the document and the version as the page showed them, whether
    people need to read it included (None for a version uploaded before that was asked)."""
    return {
        "document": document_facts(document),
        "version": {
            "id": version.pk,
            "label": version.label,
            "change_summary": version.change_summary,
            "needs_reading": version.needs_reading,
            "file": {
                "sha256": version.sha256,
                "size": version.size,
                "content_type": version.content_type,
            },
        },
    }


def contributors(document, version):
    """The author of the document and the person who supplied this version's file and summary."""
    return {document.created_by_id, version.created_by_id}


def independent_refusal(user, document, version, kind):
    if user.pk in contributors(document, version) and signing_policy.is_independent(kind):
        return (
            "The document creator and version uploader cannot sign this step. Ask another signer."
        )
    return ""


@signing_attempt
@transaction.atomic
@history.change
def approve_version(
    *,
    actor,
    document,
    version_id,
    expected_revision,
    reason="",
    proof=None,
    password_hash=None,
    request_ref="",
    shown_digest=None,
):
    return _decide_version(
        actor,
        document,
        version_id,
        expected_revision,
        proof,
        password_hash,
        request_ref,
        shown_digest,
        returning=False,
        reason=reason,
    )


@signing_attempt
@transaction.atomic
@history.change
def return_version(
    *,
    actor,
    document,
    version_id,
    expected_revision,
    reason,
    proof=None,
    request_ref="",
    shown_digest=None,
):
    """Reject a version in review. The file stays on record and a revision needs a new upload."""
    return _decide_version(
        actor,
        document,
        version_id,
        expected_revision,
        proof,
        None,
        request_ref,
        shown_digest,
        returning=True,
        reason=reason,
    )


def file_refusal(version):
    """A held version can be withdrawn or returned but cannot be used."""
    try:
        scanning.require_available(version)
    except scanning.FileHeld as exc:
        return str(exc)
    return ""


def _decide_version(
    actor,
    document,
    version_id,
    expected_revision,
    proof,
    password_hash,
    request_ref,
    shown_digest,
    *,
    returning,
    reason,
):
    signer = hold_actor(actor)  # first: before anything else this change locks
    if signer is None:
        raise PermissionDenied(MANAGE_REFUSAL)
    lock_enabled(MODULE)
    document = _locked(document)
    version = _version(document, version_id)
    signer = _signer_now(signer)  # after the last lock
    if not may_approve(signer, document.doc_type):
        raise PermissionDenied(_approval_refusal(document.doc_type))
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    _check_revision(document, expected_revision)
    if version.state != VersionState.IN_REVIEW:
        raise ValidationError(
            "Only a version in review is returned."
            if returning
            else "Only a version in review is approved."
        )
    if not returning and (refusal := file_refusal(version)):
        raise ValidationError(refusal)
    facts = signed_facts(document, version)
    _check_shown(shown_digest, facts, signer, proof=proof)
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    if returning:
        facts["reason"] = reason
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.REJECTED if returning else SignOffMeaning.APPROVED,
        record_type=SIGNED_RECORD,
        record_id=version.pk,
        facts=facts,
        request_ref=request_ref,
        kind="document_approval",
        record_revision=document.revision,
        contributors=contributors(document, version),
        proof=proof,
    )
    if returning:
        version.state = VersionState.WITHDRAWN
        version.rejection = sign_off
        version.withdrawn_by = signer
        version.withdrawn_at = sign_off.signed_at
        version.withdrawal_reason = reason
        version.save(
            update_fields=[
                "state",
                "rejection",
                "withdrawn_by",
                "withdrawn_at",
                "withdrawal_reason",
            ]
        )
    else:
        version.state = VersionState.APPROVED
        version.approval = sign_off
        version.save(update_fields=["state", "approval"])
    _advance(document)
    record_event(
        actor=signer,
        action="document.version_returned" if returning else "document.version_approved",
        reason=reason,
        obj=document,
        before={"version": version.pk, "state": VersionState.IN_REVIEW},
        after={
            **_version_payload(version),
            "sign_off": sign_off.pk,
            "meaning": sign_off.meaning,
            "signer_roles": sign_off.signer_roles,
            "signed_at": sign_off.signed_at.isoformat(),
            "checksum": sign_off.checksum,
        },
    )
    return version


def withdrawable(user, document, version, today=None):
    """Whether `user` may withdraw `version` now: a manager a draft, a version in review or one
    approved without an effective date. A signed return is a separate decision."""
    if not may_manage(user):
        return False
    return version.state in OPEN_STATES or (
        version.state == VersionState.APPROVED and version.effective_from is None
    )


@transaction.atomic
@history.change
def withdraw_version(*, actor, document, version_id, reason, expected_revision):
    """Withdraw a version that will not be used, with a reason. It is kept, shown as Withdrawn."""
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied(MANAGE_REFUSAL)
    lock_enabled(MODULE)
    document = _locked(document)
    if not may_manage(current):
        raise PermissionDenied(MANAGE_REFUSAL)
    _check_revision(document, expected_revision)
    version = _version(document, version_id)
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    if not withdrawable(current, document, version):
        if version.state == VersionState.WITHDRAWN:
            raise ValidationError("This version is already withdrawn.")
        if version.state == VersionState.APPROVED and version.effective_from is not None:
            raise ValidationError("A version with an effective date is not withdrawn.")
        raise PermissionDenied(MANAGE_REFUSAL)
    before = version.state
    version.state = VersionState.WITHDRAWN
    version.withdrawn_by = current
    version.withdrawn_at = timezone.now()
    version.withdrawal_reason = reason
    version.save(update_fields=["state", "withdrawn_by", "withdrawn_at", "withdrawal_reason"])
    _advance(document)
    record_event(
        actor=current,
        action="document.version_withdrawn",
        obj=document,
        before={"version": version.pk, "state": before},
        after=_version_payload(version),
        reason=reason,
    )
    return version


@transaction.atomic
@history.change
def schedule_version(*, actor, document, version_id, effective_from, expected_revision, reason=""):
    """Set the day an approved version takes effect (today or later); the version in effect is
    retired that day."""
    current = _manager(actor)
    lock_enabled(MODULE)
    document = _locked(document)
    _check_revision(document, expected_revision)
    today = laboratory_today()
    if document.retired_on is not None:
        raise ValidationError(RETIRED)
    version = _version(document, version_id)
    if version.state != VersionState.APPROVED or version.effective_from is not None:
        raise ValidationError("Only an approved version without an effective date takes one.")
    if refusal := file_refusal(version):
        raise ValidationError(refusal)
    check_day(effective_from, "effective_from", today)
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    replaced = unretired_version(document)
    if replaced is not None:
        if replaced.effective_from > effective_from:  # cannot happen: one version on its way
            raise ValidationError("The version in effect starts later than this day.")
        replaced.retired_on = effective_from
        replaced.save(update_fields=["retired_on"])
    version.effective_from = effective_from
    version.scheduled_by = current
    version.scheduled_at = timezone.now()
    version.save(update_fields=["effective_from", "scheduled_by", "scheduled_at"])
    _advance(document)
    record_event(
        actor=current,
        action="document.version_scheduled",
        obj=document,
        before={"version": version.pk, "effective_from": None},
        after={
            **_version_payload(version),
            "effective_from": effective_from.isoformat(),
            "replaces": replaced.pk if replaced else None,
        },
        reason=reason,
    )
    from . import reading

    reading.ask_on_schedule(current, document, version, reason=reason)
    return version


# ------------------------------------------------------------------------------ periodic review


def add_months(day, months):
    """`day` plus `months` calendar months, on the same day of the month or the last day of a
    shorter month, as PostgreSQL adds a month interval to a date (selectors.PlusMonths)."""
    years, month = divmod(day.month - 1 + months, 12)
    year = day.year + years
    last = calendar.monthrange(year, month + 1)[1]
    return day.replace(year=year, month=month + 1, day=min(day.day, last))


def clean_review_months(value):
    """None (no review period) or a whole number of months from 1 to REVIEW_MONTHS_MOST."""
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError({"review_months": "Give a whole number of months."})
    if not 1 <= value <= REVIEW_MONTHS_MOST:
        raise ValidationError(
            {
                "review_months": f"Give from 1 to {REVIEW_MONTHS_MOST} months, or leave it empty "
                "for no review period."
            }
        )
    return value


def in_effect_version(document, today):
    """The version of `document` in effect on `today`, or None."""
    return (
        Version.objects.filter(
            Q(retired_on__isnull=True) | Q(retired_on__gt=today),
            document=document,
            state=VersionState.APPROVED,
            effective_from__lte=today,
        )
        .order_by("-effective_from", "-pk")
        .first()
    )


@transaction.atomic
@history.change
def set_review_period(
    *, actor, document, review_months, reason, expected_revision, shown_version=None
):
    """Set how often the version in effect is reviewed, in months, or None for no review period,
    with a reason. Refused once the document is retired or being retired (said first: it does not
    pass). `shown_version` is the id of the version in effect the form showed (0 for none; None:
    not checked): the change is refused as stale when another version is in effect now, as on the
    day a new version takes effect, which changes no revision. Returns (document, changed)."""
    current = _manager(actor)
    lock_enabled(MODULE)
    document = _locked(document)
    if document.retired_on is not None:
        raise ValidationError(PERIOD_RETIRED)
    _check_revision(document, expected_revision)
    if shown_version is not None:
        now = in_effect_version(document, laboratory_today())
        if (now.pk if now else 0) != shown_version:
            raise ValidationError(STALE)
    review_months = clean_review_months(review_months)
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    if review_months == document.review_months:
        return document, False
    before = document.review_months
    document.review_months = review_months
    document.revision += 1
    document.save(update_fields=["review_months", "revision"])
    record_event(
        actor=current,
        action="document.review_period_set",
        obj=document,
        before={"review_months": before},
        after={"review_months": review_months},
        reason=reason,
    )
    return document, True


def review_refusal(document, version, today):
    """Why `version` of `document` cannot be reviewed on `today` ("" when it can): only the
    version in effect, of a document that is neither retired nor being retired."""
    if document.retired_on is not None:
        return REVIEW_RETIRED
    if version.status(today) != "effective":
        return REVIEW_NOT_IN_EFFECT
    return file_refusal(version)


def review_facts(document, version, outcome, note):
    """What a reviewer signs: the document and the version in effect as the page showed them,
    the review period and what the review found."""
    return {
        "document": document_facts(document),
        "version": {
            "id": version.pk,
            "label": version.label,
            # Always set for a version in effect, the only one signed; None when a form about
            # another version is drawn again to say it is no longer reviewed.
            "effective_from": (
                version.effective_from.isoformat() if version.effective_from else None
            ),
            "file": {
                "sha256": version.sha256,
                "size": version.size,
                "content_type": version.content_type,
            },
        },
        "review": {
            "outcome": outcome,
            "note": note,
            "review_months": document.review_months,
        },
    }


def review_shown(document, version):
    """What a review form shows of what is signed: review_facts without what the reviewer
    enters."""
    facts = review_facts(document, version, "", "")
    del facts["review"]["outcome"], facts["review"]["note"]
    return facts


@signing_attempt
@transaction.atomic
@history.change
def review_version(
    *,
    actor,
    document,
    version_id,
    outcome,
    note,
    expected_revision,
    reason="",
    proof=None,
    password_hash=None,
    request_ref="",
    shown_digest=None,
):
    """Review the version of `document` in effect, signed by `actor` with the meaning Reviewed
    (see the module docstring): `outcome` a models.ReviewOutcome, `note` required when a revision
    is needed. `shown_digest` is
    digest_shown of review_shown and the signer as the form showed them. Returns the review."""
    signer = hold_actor(actor)  # first: before anything else this change locks
    if signer is None:
        raise PermissionDenied(MANAGE_REFUSAL)
    lock_enabled(MODULE)
    document = _locked(document)
    version = _version(document, version_id)
    signer = _signer_now(signer)  # after the last lock
    if not may_approve(signer, document.doc_type):
        raise PermissionDenied(_approval_refusal(document.doc_type))
    if password_hash is not None and signer.password != password_hash:
        raise ValidationError({"confirm_password": PASSWORD_CHANGED})
    _check_revision(document, expected_revision)
    today = laboratory_today()
    refusal = review_refusal(document, version, today)
    if refusal:
        raise ValidationError(refusal)
    if outcome not in ReviewOutcome.values:
        raise ValidationError({"outcome": "Choose what the review found."})
    needed = outcome == ReviewOutcome.REVISION_NEEDED
    note = (note or "").strip()
    if needed and not note:
        raise ValidationError({"note": "Say what needs to change."})
    note = _text(note, "note", "A note", TEXT_LIMIT, required=False)
    _check_shown(shown_digest, review_shown(document, version), signer, proof=proof)
    reason = _text(reason, "reason", "A reason", TEXT_LIMIT)
    sign_off = signoffs.sign(
        signer=signer,
        meaning=SignOffMeaning.REVIEWED,
        record_type=SIGNED_RECORD,
        record_id=version.pk,
        facts=review_facts(document, version, outcome, note),
        kind="document_review",
        record_revision=document.revision,
        contributors=contributors(document, version),
        proof=proof,
        request_ref=request_ref,
    )
    # The review is of the laboratory's day it is signed on: when midnight passed while this
    # change ran, the version is checked again on that day (the whole change, its sign-off
    # included, is undone when it is no longer in effect).
    today = day_of(sign_off.signed_at)
    refusal = review_refusal(document, version, today)
    if refusal:
        raise ValidationError(refusal)
    review = Review.objects.create(
        document=document,
        version=version,
        outcome=outcome,
        note=note,
        reviewed_on=today,
        sign_off=sign_off,
    )
    _advance(document)
    record_event(
        actor=signer,
        action="document.reviewed",
        obj=document,
        reason=reason,
        after={
            "version": version.pk,
            "review": review.pk,
            "outcome": outcome,
            "reviewed_on": today.isoformat(),
            "review_months": document.review_months,
            "sign_off": sign_off.pk,
            "meaning": sign_off.meaning,
            "signer_roles": sign_off.signer_roles,
            "signed_at": sign_off.signed_at.isoformat(),
            "checksum": sign_off.checksum,
        },
    )
    return review


def signature_facts(version, sign_off, kind, meaning, *, record_type=SIGNED_RECORD, record_id=None):
    """Check the frozen file and immutable identifiers. A document can be retitled later."""
    if (
        sign_off is None
        or sign_off.record_type != record_type
        or sign_off.record_id != (version.pk if record_id is None else record_id)
        or sign_off.meaning != meaning
        or (sign_off.version == 2 and sign_off.kind != kind)
        or not signoffs.intact(sign_off)
    ):
        return None
    facts = signoffs.signed(sign_off).get("record")
    if not isinstance(facts, dict):
        return None
    document = facts.get("document")
    shown = facts.get("version")
    if not isinstance(document, dict) or not isinstance(shown, dict):
        return None
    # Signatures from before laboratory selection cover organization-wide documents.
    laboratory_id = document.get("laboratory_id")
    if (
        type(document.get("id")) is not int
        or document["id"] != version.document_id
        or (laboratory_id is not None and type(laboratory_id) is not int)
        or laboratory_id != version.document.laboratory_id
        or type(shown.get("id")) is not int
        or shown["id"] != version.pk
        or shown.get("label") != version.label
        or shown.get("file")
        != {"sha256": version.sha256, "size": version.size, "content_type": version.content_type}
    ):
        return None
    return facts


def decision_intact(version, sign_off):
    returned = version.rejection_id is not None
    if sign_off is None or sign_off.pk != (
        version.rejection_id if returned else version.approval_id
    ):
        return False
    meaning = SignOffMeaning.REJECTED if returned else SignOffMeaning.APPROVED
    facts = signature_facts(version, sign_off, "document_approval", meaning)
    if not facts or facts["version"].get("change_summary") != version.change_summary:
        return False
    shown = facts["version"]
    if (sign_off.version == 2 or "needs_reading" in shown) and shown.get(
        "needs_reading"
    ) is not version.needs_reading:
        return False
    if not returned:
        return True
    return (
        sign_off.signed_by_id == version.withdrawn_by_id
        and sign_off.signed_at == version.withdrawn_at
        and facts.get("reason") == version.withdrawal_reason
    )


def review_intact(review):
    facts = signature_facts(
        review.version, review.sign_off, "document_review", SignOffMeaning.REVIEWED
    )
    return bool(
        facts
        and review.document_id == review.version.document_id
        and review.version.effective_from is not None
        and facts["version"].get("effective_from") == review.version.effective_from.isoformat()
        and isinstance(facts.get("review"), dict)
        and facts["review"].get("outcome") == review.outcome
        and facts["review"].get("note") == review.note
    )
