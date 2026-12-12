"""Changes and periodic reviews. Each write holds the system through its audit event."""

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Q
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from core import history as record_history
from core import modules, signoffs
from core.models import SignOffMeaning
from core.signing import signing_attempt
from documents.selectors import PlusMonths
from documents.services import digest_shown
from nonconformance.models import Nonconformance

from .common import (
    check_internal_password,
    entry_contributors,
    event,
    lock_actor,
    lock_system,
    may_manage,
    require_reader,
    require_worker,
    text,
)
from .models import (
    ChangeDecision,
    ChangeNotice,
    LinkRemoval,
    SoftwareSystem,
    SoftwareVersion,
    SystemLink,
    SystemReview,
    ValidationException,
)
from .plans import clone_plan, require_approved_plan
from .register import _create_version

NO_RELEASE = "Start validation from the last approved version. This system has no approval yet."
CHANGED = "What you were shown has changed. Read the updated record before signing."
REVIEW_RECORD = SoftwareSystem._meta.label_lower
Status = SoftwareVersion.Status


def _work(actor, pk, revision, *, manager=False, link=False):
    actor = lock_actor(actor)
    if manager and not may_manage(actor):
        raise PermissionDenied
    if link:
        try:
            modules.lock_enabled("nonconformance")
        except modules.ModuleOff:
            # The secondary module is off. Lab eVal itself is still available.
            raise Http404 from None
    system = lock_system(pk, revision)
    require_worker(actor, system)
    record_history.track("eval", system)
    return actor, system


@transaction.atomic
@record_history.change
def add_change(*, actor, pk, revision, changes, effect, supplier_release=False, reason=""):
    actor, system = _work(actor, pk, revision)
    if type(supplier_release) is not bool:
        raise ValidationError("Indicate whether the supplier applied the release.")
    notice = ChangeNotice.objects.create(
        system=system,
        changes=text(changes, "changes"),
        effect=text(effect, "effect"),
        supplier_release=supplier_release,
        created_by=actor,
    )
    event(
        actor,
        system,
        "labeval.change_recorded",
        reason=text(reason, "reason"),
        after={"notice_id": notice.pk, "supplier_release": supplier_release},
    )
    return notice


def _pending(system, change_pk):
    notice = get_object_or_404(system.notices, pk=change_pk)
    if hasattr(notice, "decision"):
        raise ValidationError("This change already has a decision.")
    return notice


@transaction.atomic
@record_history.change
def waive_change(*, actor, pk, revision, change_pk, reason):
    actor, system = _work(actor, pk, revision)
    notice = _pending(system, change_pk)
    decision = ChangeDecision.objects.create(
        notice=notice, reason=text(reason, "reason"), created_by=actor
    )
    event(
        actor,
        system,
        "labeval.no_validation_needed",
        after={"notice_id": notice.pk},
        reason=decision.reason,
    )
    return decision


@transaction.atomic
@record_history.change
def validate_change(*, actor, pk, revision, change_pk, reason, **details):
    from .release import approved_decision

    actor, system = _work(actor, pk, revision)
    notice = _pending(system, change_pk)
    reason = text(reason, "reason")
    previous = system.versions.filter(status=Status.APPROVED).first()
    if not previous:
        raise ValidationError(NO_RELEASE)
    approved_decision(previous)
    source = require_approved_plan(previous)
    version = _create_version(actor, system, changes=notice.changes, reason=reason, **details)
    plan = clone_plan(actor, version, source, reason=reason)
    ChangeDecision.objects.create(notice=notice, version=version, reason=reason, created_by=actor)
    event(
        actor,
        system,
        "labeval.change_validation_started",
        after={
            "notice_id": notice.pk,
            "version_id": version.pk,
            "plan_id": plan.pk,
            "source_plan_id": source.pk,
        },
        reason=reason,
    )
    return plan


@transaction.atomic
@record_history.change(reason_field="note")
def link_record(*, actor, pk, revision, number, note):
    actor, system = _work(actor, pk, revision, link=True)
    record = (
        Nonconformance.objects.select_for_update()
        .filter(number=text(number, "number", 20).upper())
        .first()
    )
    if not record:
        raise ValidationError({"number": "Enter an existing nonconformance number."})
    if system.links.filter(nonconformance=record, removal__isnull=True).exists():
        raise ValidationError({"number": "This nonconformance is already linked."})
    link = SystemLink.objects.create(
        system=system,
        nonconformance=record,
        number=record.number,
        note=text(note, "note"),
        created_by=actor,
    )
    event(
        actor,
        system,
        "labeval.nonconformance_linked",
        reason=link.note,
        after={"link_id": link.pk, "number": link.number},
    )
    return link


@transaction.atomic
@record_history.change
def unlink_record(*, actor, pk, revision, link_pk, reason):
    actor, system = _work(actor, pk, revision, link=True)
    link = get_object_or_404(system.links, pk=link_pk)
    if hasattr(link, "removal"):
        raise ValidationError("This link was already removed.")
    removal = LinkRemoval.objects.create(link=link, reason=text(reason, "reason"), created_by=actor)
    event(
        actor,
        system,
        "labeval.nonconformance_unlinked",
        after={"link_id": link.pk, "number": link.number},
        reason=removal.reason,
    )
    return removal


@transaction.atomic
@record_history.change
def set_interval(*, actor, pk, revision, review_months, reason):
    actor, system = _work(actor, pk, revision, manager=True)
    if review_months is not None and (
        type(review_months) is not int or not 1 <= review_months <= 32767
    ):
        raise ValidationError({"review_months": "Enter 1 to 32767 whole months or leave blank."})
    if review_months == system.review_months:
        raise ValidationError({"review_months": "Change the interval before saving."})
    previous = system.review_months
    system.review_months = review_months
    system.save(update_fields=["review_months"])
    event(
        actor,
        system,
        "labeval.review_interval_changed",
        before={"review_months": previous},
        after={"review_months": review_months},
        reason=text(reason, "reason"),
    )
    return system


def lab_day(moment=None):
    return timezone.localdate(moment, timezone=timezone.get_default_timezone())


def scheduled_reviews():
    """Systems due for periodic review, for an already authorized reader of the register.
    Calendar months clamp to month end. A later release never restarts the clock."""
    reviews = SystemReview.objects.filter(system_id=OuterRef("pk"))
    approvals = SoftwareVersion.objects.filter(
        system_id=OuterRef("pk"), approved_on__isnull=False
    ).order_by("pk")
    return (
        SoftwareSystem.objects.filter(retired_on__isnull=True, review_months__isnull=False)
        .annotate(
            last_review=reviews.values("signed_on")[:1],
            first_approval=approvals.values("approved_on")[:1],
        )
        .filter(first_approval__isnull=False)
        .annotate(due_on=PlusMonths(Coalesce("last_review", "first_approval"), F("review_months")))
    )


def review_due_on(system):
    """For a system already read through the register's permissions."""
    return scheduled_reviews().filter(pk=system.pk).values_list("due_on", flat=True).first()


def filter_reviews(systems, user, today, *, due="", mine=False):
    if mine:
        systems = systems.filter(owner=user)
    if due == "overdue":
        systems = systems.filter(due_on__lt=today)
    elif due == "soon":
        systems = systems.filter(due_on__range=(today, today + timedelta(days=30)))
    return systems


def review_schedule(user, *, today=None, due="", mine=False):
    require_reader(user)
    return filter_reviews(
        scheduled_reviews().select_related("owner"), user, today or lab_day(), due=due, mine=mine
    )


@transaction.atomic
@record_history.change
def retire_system(*, actor, pk, revision, reason, records_location):
    actor, system = _work(actor, pk, revision, manager=True)
    system.retirement_reason = text(reason, "reason")
    system.records_location = text(records_location, "records_location")
    system.retired_on = lab_day()
    system.retired_by = actor
    versions = system.versions.exclude(status=Status.RETIRED)
    ids = list(versions.values_list("pk", flat=True))
    versions.update(status=Status.RETIRED, retired_on=system.retired_on)
    system.save(update_fields=["retirement_reason", "records_location", "retired_on", "retired_by"])
    event(
        actor,
        system,
        "labeval.system_retired",
        after={
            "versions": ids,
            "retired_on": system.retired_on.isoformat(),
            "records_location": system.records_location,
        },
        reason=system.retirement_reason,
    )
    return system


def signed_review(review):
    """Use the signed snapshot on the detail page and as the next review's boundary."""
    signature = review.sign_off
    if (
        signoffs.intact(signature)
        and signature.record_type == REVIEW_RECORD
        and signature.record_id == review.system_id
        and signature.meaning == SignOffMeaning.REVIEWED
    ):
        facts = signoffs.signed(signature).get("record")
        if (
            isinstance(facts, dict)
            and facts.get("system_id") == review.system_id
            and isinstance(facts.get("through"), dict)
            and (
                signature.version == 1
                or (
                    signature.kind == "eval_review"
                    and signature.record_revision == facts.get("revision")
                )
            )
        ):
            return facts
    raise ValidationError("This review’s signature could not be verified.")


def review_facts(system):
    """Read under the system lock or one_reading. Never rely on clock precision for 'since'.

    All six series are append-only. Under the system lock a later entry, even a decision
    on a notice already reviewed, always gets a higher id in its own series.
    """
    from .exceptions import entry_facts, issue_facts

    last = system.reviews.select_related("sign_off").first()
    seen = signed_review(last)["through"].copy() if last else {}

    def additions(rows, initial, followup):
        rows = rows.filter(
            Q(pk__gt=seen.get(initial, 0)) | Q(**{f"{followup}__pk__gt": seen.get(followup, 0)})
        ).select_related(followup)
        for row in rows.order_by("pk"):
            action = getattr(row, followup, None)
            seen[initial] = max(seen.get(initial, 0), row.pk)
            if action:
                seen[followup] = max(seen.get(followup, 0), action.pk)
            yield row, action

    notices = [
        {
            **entry_facts(notice),
            "changes": notice.changes,
            "effect": notice.effect,
            "supplier_release": notice.supplier_release,
            "decision": {
                **entry_facts(decision),
                "reason": decision.reason,
                "version_id": decision.version_id,
            }
            if decision
            else None,
        }
        for notice, decision in additions(system.notices, "notice", "decision")
    ]
    issues = ValidationException.objects.filter(version__system=system)
    exceptions = [
        {**issue_facts(issue), "version_id": issue.version_id}
        for issue, _ in additions(issues, "exception", "resolution")
    ]
    links = [
        {
            **entry_facts(link),
            "number": link.number,
            "note": link.note,
            "removal": {**entry_facts(removal), "reason": removal.reason} if removal else None,
        }
        for link, removal in additions(system.links, "link", "removal")
    ]
    versions = [
        {
            "id": version.pk,
            "label": version.label,
            "status": version.get_status_display(),
            "changes": version.changes,
            "limits": version.limits,
            "approved_on": version.approved_on.isoformat() if version.approved_on else None,
            "retired_on": version.retired_on.isoformat() if version.retired_on else None,
        }
        for version in system.versions.all()
    ]
    due = review_due_on(system)
    return {
        "system_id": system.pk,
        "name": system.name,
        "revision": system.revision,
        "zone": settings.TIME_ZONE,
        "previous": last.sign_off_id if last else None,
        "since": (last.sign_off.signed_at if last else system.created_at).isoformat(),
        "review_months": system.review_months,
        "due_on": due.isoformat() if due else None,
        "versions": versions,
        "notices": notices,
        "exceptions": exceptions,
        "links": links,
        "through": seen,
    }


def signing_key(actor, facts):
    return digest_shown(
        {"review": facts, "username": actor.username, "roles": signoffs.roles_label(actor)}, actor
    )


def _review_contributors(system, facts):
    return {
        *system.versions.values_list("created_by_id", flat=True),
        *entry_contributors(facts["notices"], "decision"),
        *entry_contributors(facts["exceptions"], "resolution"),
        *entry_contributors(facts["links"], "removal"),
    }


@signing_attempt
@transaction.atomic
@record_history.change(reason_field="conclusion")
def sign_review(
    *, actor, pk, revision, conclusion, shown, proof=None, password_hash=None, request_ref=""
):
    actor, system = _work(actor, pk, revision)
    if not system.approved:
        raise ValidationError("Review the system after its first approval for use.")
    facts = review_facts(system)
    actor.refresh_from_db()
    require_worker(actor, system)
    if not shown or not constant_time_compare(shown, signing_key(actor, facts)):
        raise ValidationError(CHANGED)
    if proof is None:
        check_internal_password(actor, password_hash)
    conclusion = text(conclusion, "conclusion")
    signature = signoffs.sign(
        signer=actor,
        proof=proof,
        kind="eval_review",
        record_revision=system.revision,
        contributors=_review_contributors(system, facts),
        record_type=REVIEW_RECORD,
        record_id=system.pk,
        meaning=SignOffMeaning.REVIEWED,
        facts={**facts, "conclusion": conclusion},
        request_ref=request_ref,
    )
    review = SystemReview.objects.create(
        system=system, sign_off=signature, signed_on=lab_day(signature.signed_at)
    )
    event(
        actor,
        system,
        "labeval.review_signed",
        reason=conclusion,
        after={
            "review_id": review.pk,
            "sign_off": signature.pk,
            "checksum": signature.checksum,
            "signed_at": signature.signed_at.isoformat(),
            "meaning": signature.meaning,
        },
    )
    return review
