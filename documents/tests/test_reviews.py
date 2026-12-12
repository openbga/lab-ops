"""Periodic review of controlled documents through the services, the selectors and the database:
the review period, signed reviews of the version in effect, the next review and review state worked
out on each reading, the triggers that keep a review as it was signed, the migration that refuses
to be reversed over recorded reviews, and the demonstration seed. Synthetic data only."""

import itertools
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.http import Http404
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from core import signoffs
from core.models import AuditEvent, SignOff
from documents import selectors, services
from documents.models import Document, Review, ReviewOutcome, Version

from .conftest import grant

NO_CHANGE = ReviewOutcome.NO_CHANGE
REVISION = ReviewOutcome.REVISION_NEEDED


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


@contextmanager
def at(moment):
    """Run as if it were `moment` (an aware datetime, or a day, taken as noon on the laboratory's
    calendar), a microsecond later at each reading."""
    if not isinstance(moment, datetime):
        moment = timezone.make_aware(datetime.combine(moment, time(12)))
    ticks = itertools.count()
    with mock.patch(
        "django.utils.timezone.now",
        side_effect=lambda: moment + timedelta(microseconds=next(ticks)),
    ):
        yield


def new_document(actor, team, number="SOP-CHEM-012", doc_type="procedure"):
    return services.create_document(
        actor=actor, number=number, title="Glucose assay", doc_type=doc_type, owner_team=team
    )


def upload(actor, document, pdf, label="1"):
    document = fresh(document)
    return services.add_version(
        actor=actor,
        document=document,
        label=label,
        change_summary="First issue.",
        upload=pdf,
        expected_revision=document.revision,
    )


def submit(actor, document, version):
    document = fresh(document)
    services.submit_version(
        actor=actor,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )


def approve(approver, document, version):
    document = fresh(document)
    services.approve_version(
        actor=approver,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="Checked the draft and its file.",
    )


def schedule(actor, document, version, day):
    document = fresh(document)
    services.schedule_version(
        actor=actor,
        document=document,
        version_id=version.pk,
        effective_from=day,
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )


def in_effect(lead, director, document, pdf, label="1", day=None):
    """A version approved and in effect from `day` (default today), the steps taken on that day."""
    day = day or timezone.localdate()
    with at(day):
        version = upload(lead, document, pdf, label)
        submit(lead, document, version)
        approve(director, document, version)
        schedule(lead, document, version, day)
    return fresh(version)


def review(
    actor,
    document,
    version,
    outcome=NO_CHANGE,
    note="",
    *,
    reason="Complete the periodic document review.",
    **kwargs,
):
    document = fresh(document)
    kwargs.setdefault("expected_revision", document.revision)
    return services.review_version(
        actor=actor,
        document=document,
        version_id=version.pk,
        outcome=outcome,
        note=note,
        reason=reason,
        **kwargs,
    )


def set_period(actor, document, months, reason="The laboratory's rule.", **kwargs):
    document = fresh(document)
    kwargs.setdefault("expected_revision", document.revision)
    return services.set_review_period(
        actor=actor, document=document, review_months=months, reason=reason, **kwargs
    )


def reading(document, today=None):
    """The document as the list reads it (selectors.with_current and with_review)."""
    today = today or timezone.localdate()
    return selectors.with_review(
        selectors.with_current(Document.objects.filter(pk=document.pk), today), today
    ).get()


@pytest.fixture
def document(module_on, lead, team):
    return new_document(lead, team)


@pytest.fixture
def current(lead, director, document, pdf):
    """Version 1 of the document, in effect today."""
    return in_effect(lead, director, document, pdf)


@pytest.fixture
def second_approver(make_user):
    return grant(make_user("approver2", "technical"), "approve_procedures")


# ------------------------------------------------------------------------------ review period


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["lead", "admin"])
def test_a_supervisor_or_admin_sets_changes_and_clears_the_period(
    request, document, who, module_on
):
    actor = request.getfixturevalue(who)
    assert document.review_months is None
    revision = document.revision
    result, changed = set_period(actor, document, 12, reason="Policy of the laboratory.")
    assert changed and result.review_months == 12 and result.revision == revision + 1
    result, changed = set_period(actor, document, 24, reason="Changed to two years.")
    assert changed and fresh(document).review_months == 24
    result, changed = set_period(actor, document, None, reason="No longer reviewed on a period.")
    assert changed and fresh(document).review_months is None
    assert fresh(document).revision == revision + 3
    events = list(AuditEvent.objects.filter(action="document.review_period_set"))
    assert [(e.before, e.after, e.reason) for e in events] == [
        ({"review_months": None}, {"review_months": 12}, "Policy of the laboratory."),
        ({"review_months": 12}, {"review_months": 24}, "Changed to two years."),
        ({"review_months": 24}, {"review_months": None}, "No longer reviewed on a period."),
    ]
    assert {e.actor_id for e in events} == {actor.pk}
    assert {e.object_id for e in events} == {str(document.pk)}


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["", "   ", None])
def test_a_reason_is_required_for_the_period(document, lead, reason):
    with pytest.raises(ValidationError) as caught:
        set_period(lead, document, 12, reason=reason)
    assert "reason" in caught.value.error_dict
    assert fresh(document).review_months is None


@pytest.mark.django_db
def test_the_reason_has_a_length_limit(document, lead):
    with pytest.raises(ValidationError) as caught:
        set_period(lead, document, 12, reason="x" * (services.TEXT_LIMIT + 1))
    assert "reason" in caught.value.error_dict
    set_period(lead, document, 12, reason="x" * services.TEXT_LIMIT)
    assert fresh(document).review_months == 12


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("months", "accepted"),
    [
        (0, False),
        (1, True),
        (60, True),
        (61, False),
        (-1, False),
        ("12", False),
        (12.5, False),
        (True, False),
    ],
)
def test_the_period_is_from_one_to_sixty_whole_months(document, lead, months, accepted):
    if accepted:
        set_period(lead, document, months)
        assert fresh(document).review_months == months
    else:
        with pytest.raises(ValidationError) as caught:
            set_period(lead, document, months)
        assert "review_months" in caught.value.error_dict
        assert fresh(document).review_months is None
        assert not AuditEvent.objects.filter(action="document.review_period_set").exists()


@pytest.mark.django_db
def test_the_same_period_changes_nothing(document, lead):
    set_period(lead, document, 12)
    before = fresh(document)
    events = AuditEvent.objects.count()
    result, changed = set_period(lead, document, 12, reason="Confirmed again.")
    assert not changed and result.revision == before.revision
    assert fresh(document).revision == before.revision
    assert AuditEvent.objects.count() == events
    # Nor does clearing a period that is not set.
    other = new_document(lead, document.owner_team, number="SOP-CHEM-099")
    _, changed = set_period(lead, other, None)
    assert not changed and fresh(other).revision == other.revision


@pytest.mark.django_db
def test_a_stale_revision_refuses_the_period(document, lead):
    stale = document.revision
    set_period(lead, document, 12)
    with pytest.raises(ValidationError, match="changed after you opened"):
        set_period(lead, document, 24, expected_revision=stale)
    with pytest.raises(ValidationError, match="changed after you opened"):
        set_period(lead, document, 24, expected_revision=None)
    assert fresh(document).review_months == 12


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_keeps_its_period(document, lead, director, pdf, retired_in):
    set_period(lead, document, 12)
    in_effect(lead, director, document, pdf)
    document = fresh(document)
    services.retire_document(
        actor=lead,
        document=document,
        retired_on=timezone.localdate() + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=document.revision,
    )
    with pytest.raises(ValidationError, match="not changed"):
        set_period(lead, document, 24)
    assert fresh(document).review_months == 12


@pytest.mark.django_db
def test_only_supervisors_set_the_period(document, lead, tech, agent, director, policy_approver):
    for account in (tech, agent, director, policy_approver):
        with pytest.raises(PermissionDenied):
            set_period(account, document, 12)
    assert fresh(document).review_months is None
    assert not AuditEvent.objects.filter(action="document.review_period_set").exists()


@pytest.mark.django_db
def test_an_approver_who_is_also_a_supervisor_sets_the_period(document, lead):
    set_period(grant(lead, "approve_procedures"), document, 6)
    assert fresh(document).review_months == 6


# ------------------------------------------------------------------------------ reviewing


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("outcome", "note"),
    [
        (NO_CHANGE, ""),
        (NO_CHANGE, "Read it, nothing to change."),
        (REVISION, "Section 4 is out of date."),
    ],
)
def test_an_approver_of_the_type_reviews_the_version_in_effect(
    document, lead, director, current, outcome, note
):
    set_period(lead, document, 12)
    before = fresh(document)
    signed_before = SignOff.objects.count()
    result = review(director, document, current, outcome, f"  {note}  " if note else "")
    assert isinstance(result, Review)
    assert (result.document_id, result.version_id) == (document.pk, current.pk)
    assert (result.outcome, result.note) == (outcome, note)
    assert result.reviewed_on == timezone.localdate()
    assert fresh(document).revision == before.revision + 1
    assert SignOff.objects.count() == signed_before + 1
    # The sign-off: the meaning Reviewed, of the version, what was shown, intact.
    sign_off = result.sign_off
    assert sign_off.meaning == "reviewed" and sign_off.signed_by_id == director.pk
    assert sign_off.record_type == "documents.version" and sign_off.record_id == current.pk
    assert signoffs.intact(sign_off)
    facts = signoffs.signed(sign_off)["record"]
    assert facts == services.review_facts(fresh(document), fresh(current), outcome, note)
    assert facts["review"] == {"outcome": outcome, "note": note, "review_months": 12}
    assert facts["version"]["file"]["sha256"] == current.sha256
    assert facts["document"]["number"] == "SOP-CHEM-012"
    # The audit event carries coded values, never the note.
    event = AuditEvent.objects.get(action="document.reviewed")
    assert event.object_type == "documents.document" and event.object_id == str(document.pk)
    assert (
        event.actor_id == director.pk and event.reason == "Complete the periodic document review."
    )
    assert event.after == {
        "version": current.pk,
        "review": result.pk,
        "outcome": outcome,
        "reviewed_on": result.reviewed_on.isoformat(),
        "review_months": 12,
        "sign_off": sign_off.pk,
        "meaning": "reviewed",
        "signer_roles": sign_off.signer_roles,
        "signed_at": sign_off.signed_at.isoformat(),
        "checksum": sign_off.checksum,
    }
    if note:
        assert note not in str(event.before) + str(event.after) + event.reason


@pytest.mark.django_db
def test_no_review_period_is_needed_and_a_review_can_come_at_any_time(document, director, current):
    assert fresh(document).review_months is None
    review(director, document, current)
    review(director, document, current, REVISION, "Needs an update.")
    assert Review.objects.filter(version=current).count() == 2


@pytest.mark.django_db
def test_a_supervisor_with_the_capability_reviews(document, lead, current):
    grant(lead, "approve_procedures")
    assert review(User.objects.get(pk=lead.pk), document, current).outcome == NO_CHANGE


@pytest.mark.django_db
def test_a_revision_needed_review_needs_a_note(document, director, current):
    for note in ("", "   ", None):
        with pytest.raises(ValidationError) as caught:
            review(director, document, current, REVISION, note)
        assert "note" in caught.value.error_dict
    assert not Review.objects.exists() and not SignOff.objects.filter(meaning="reviewed").exists()


@pytest.mark.django_db
def test_the_note_has_a_length_limit_and_is_optional_when_no_change_is_needed(
    document, director, current
):
    with pytest.raises(ValidationError) as caught:
        review(director, document, current, NO_CHANGE, "x" * (services.TEXT_LIMIT + 1))
    assert "note" in caught.value.error_dict
    assert review(director, document, current, NO_CHANGE, None).note == ""
    assert len(review(director, document, current, REVISION, "x" * services.TEXT_LIMIT).note) == (
        services.TEXT_LIMIT
    )


@pytest.mark.django_db
@pytest.mark.parametrize("outcome", ["", "approved", "NO_CHANGE", None])
def test_an_unknown_outcome_is_refused(document, director, current, outcome):
    with pytest.raises(ValidationError) as caught:
        review(director, document, current, outcome, "x")
    assert "outcome" in caught.value.error_dict
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_only_an_approver_of_the_documents_type_reviews(
    document, lead, admin, tech, agent, policy_approver, current
):
    revision = fresh(document).revision
    for account in (lead, admin, tech, agent, policy_approver):
        with pytest.raises(PermissionDenied):
            review(account, document, current)
    assert not Review.objects.exists()
    assert not AuditEvent.objects.filter(action="document.reviewed").exists()
    assert fresh(document).revision == revision


@pytest.mark.django_db
def test_a_grant_that_has_ended_does_not_review(document, director, current):
    permission = director.user_permissions.get(codename="approve_procedures")
    CapabilityEnd.objects.create(
        user=director, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        review(User.objects.get(pk=director.pk), document, current)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_an_inactive_account_does_not_review(document, director, current):
    User.objects.filter(pk=director.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        review(director, document, current)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_grant_without_a_role_does_not_review(document, make_user, current):
    loose = grant(make_user("loose"), "approve_procedures")
    with pytest.raises(PermissionDenied):
        review(loose, document, current)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stage",
    ["draft", "in_review", "approved", "scheduled", "retired", "withdrawn"],
)
def test_only_the_version_in_effect_is_reviewed(document, lead, director, pdf, stage):
    today = timezone.localdate()
    if stage == "retired":
        target = in_effect(lead, director, document, pdf, "1", day=today - timedelta(days=40))
        in_effect(lead, director, document, pdf, "2")
    else:
        target = upload(lead, document, pdf, "1")
    if stage in {"in_review", "approved", "scheduled"}:
        submit(lead, document, target)
    if stage in {"approved", "scheduled"}:
        approve(director, document, target)
    if stage == "scheduled":
        schedule(lead, document, target, today + timedelta(days=3))
    if stage == "withdrawn":
        services.withdraw_version(
            actor=lead,
            document=fresh(document),
            version_id=target.pk,
            reason="Wrong file.",
            expected_revision=fresh(document).revision,
        )
    with pytest.raises(ValidationError, match=services.REVIEW_NOT_IN_EFFECT):
        review(director, document, target)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_version_of_another_document_is_not_found(document, lead, director, team, current, pdf):
    other = new_document(lead, team, number="SOP-CHEM-099")
    other_version = in_effect(lead, director, other, pdf)
    with pytest.raises(Http404):
        review(director, document, other_version)
    with pytest.raises(Http404):
        services.review_version(
            actor=director,
            document=fresh(document),
            version_id=999999,
            outcome=NO_CHANGE,
            note="",
            expected_revision=fresh(document).revision,
            reason="Complete the periodic document review.",
        )
    assert not Review.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_is_not_reviewed(
    document, lead, director, current, retired_in
):
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=timezone.localdate() + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    with pytest.raises(ValidationError, match=services.REVIEW_RETIRED):
        review(director, document, current)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_stale_revision_refuses_the_review(document, director, current):
    stale = fresh(document).revision - 1
    with pytest.raises(ValidationError, match="changed after you opened"):
        review(director, document, current, expected_revision=stale)
    with pytest.raises(ValidationError, match="changed after you opened"):
        review(director, document, current, expected_revision=None)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_changed_password_refuses_the_signing(document, director, current):
    with pytest.raises(ValidationError) as caught:
        review(director, document, current, password_hash="not-the-stored-hash")
    assert "confirm_password" in caught.value.error_dict
    assert not Review.objects.exists() and not SignOff.objects.filter(meaning="reviewed").exists()
    assert review(director, document, current, password_hash=fresh(director).password)


@pytest.mark.django_db
def test_every_review_advances_the_revision(document, director, current):
    revision = fresh(document).revision
    review(director, document, current)
    review(director, document, current, REVISION, "Out of date.")
    assert fresh(document).revision == revision + 2


@pytest.mark.django_db
def test_the_review_day_is_the_laboratorys_date(settings, module_on, lead, director, team, pdf):
    """22:30 on 1 December in New York is 2 December in UTC."""
    settings.TIME_ZONE = "America/New_York"
    moment = datetime(2026, 12, 2, 3, 30, tzinfo=UTC)
    assert moment.date() == date(2026, 12, 2)
    assert moment.astimezone(timezone.get_default_timezone()).date() == date(2026, 12, 1)
    with at(moment):
        document = new_document(lead, team)
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        approve(director, document, version)
        schedule(lead, document, version, timezone.localdate())
        result = review(director, document, version)
        assert timezone.localdate() == date(2026, 12, 1)
    assert result.reviewed_on == date(2026, 12, 1)
    assert fresh(version).effective_from == date(2026, 12, 1)
    event = AuditEvent.objects.get(action="document.reviewed")
    assert event.after["reviewed_on"] == "2026-12-01"


# ------------------------------------------------------------------------------ next review


@pytest.mark.django_db
def test_without_a_period_there_is_no_next_review_and_no_state(document, director, current):
    found = reading(document)
    assert found.next_review is None and found.review_code == ""
    review(director, document, current)
    found = reading(document)
    assert found.next_review is None and found.review_code == ""
    assert found.last_review_on == timezone.localdate()
    assert found.review_rank == date.max


@pytest.mark.django_db
def test_the_next_review_follows_the_effective_date(document, lead, director, pdf):
    today = timezone.localdate()
    in_effect(lead, director, document, pdf, day=today - timedelta(days=100))
    set_period(lead, document, 6)
    found = reading(document)
    expected = services.add_months(today - timedelta(days=100), 6)
    assert found.next_review == expected and found.review_rank == expected
    assert found.last_review_on is None and found.last_review_outcome is None
    assert found.review_code == selectors.REVIEW_NOT_DUE


@pytest.mark.django_db
def test_a_review_that_found_no_change_moves_the_next_review(document, lead, director, pdf):
    today = timezone.localdate()
    version = in_effect(lead, director, document, pdf, day=today - timedelta(days=100))
    set_period(lead, document, 3)
    assert reading(document).review_code == selectors.REVIEW_OVERDUE
    day = today - timedelta(days=10)
    with at(day):
        review(director, document, version, NO_CHANGE, "Nothing to change.")
    found = reading(document)
    assert found.next_review == services.add_months(day, 3)
    assert found.last_review_on == day and found.last_review_outcome == NO_CHANGE
    assert found.review_code == selectors.REVIEW_NOT_DUE


@pytest.mark.django_db
def test_a_later_revision_needed_review_marks_the_document_without_moving_the_date(
    document, lead, director, pdf
):
    today = timezone.localdate()
    version = in_effect(lead, director, document, pdf, day=today - timedelta(days=100))
    set_period(lead, document, 12)
    with at(today - timedelta(days=20)):
        review(director, document, version, NO_CHANGE)
    clear_on = today - timedelta(days=20)
    with at(today - timedelta(days=5)):
        review(director, document, version, REVISION, "Section 2 is out of date.")
    found = reading(document)
    assert found.next_review == services.add_months(clear_on, 12)
    assert found.last_review_on == today - timedelta(days=5)
    assert found.last_review_outcome == REVISION
    assert found.review_code == selectors.REVIEW_REVISION
    # A review after it that finds no change needed clears the mark and moves the date.
    review(director, document, version, NO_CHANGE)
    found = reading(document)
    assert found.next_review == services.add_months(today, 12)
    assert found.review_code == selectors.REVIEW_NOT_DUE


@pytest.mark.django_db
def test_a_revision_needed_review_wins_over_an_overdue_date(document, lead, director, pdf):
    today = timezone.localdate()
    version = in_effect(lead, director, document, pdf, day=today - timedelta(days=400))
    set_period(lead, document, 6)
    with at(today - timedelta(days=1)):
        review(director, document, version, REVISION, "Needs a rewrite.")
    found = reading(document)
    assert found.next_review < today and found.review_code == selectors.REVIEW_REVISION


@pytest.mark.django_db
def test_a_review_of_an_earlier_version_does_not_count_once_a_new_version_takes_effect(
    document, lead, director, pdf
):
    today = timezone.localdate()
    first = in_effect(lead, director, document, pdf, "1", day=today - timedelta(days=90))
    set_period(lead, document, 12)
    with at(today - timedelta(days=60)):
        review(director, document, first, REVISION, "Out of date.")
    assert reading(document).review_code == selectors.REVIEW_REVISION
    second = in_effect(lead, director, document, pdf, "2", day=today - timedelta(days=20))
    found = reading(document)
    assert found.current_id == second.pk
    assert found.last_review_on is None and found.last_review_outcome is None
    assert found.next_review == services.add_months(today - timedelta(days=20), 12)
    assert found.review_code == selectors.REVIEW_NOT_DUE
    assert Review.objects.filter(version=first).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("start", "months", "expected"),
    [
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2028, 1, 31), 1, date(2028, 2, 29)),
        (date(2028, 2, 29), 12, date(2029, 2, 28)),
        (date(2028, 2, 29), 48, date(2032, 2, 29)),
        (date(2026, 3, 31), 1, date(2026, 4, 30)),
        (date(2026, 8, 31), 6, date(2027, 2, 28)),
        (date(2026, 12, 15), 1, date(2027, 1, 15)),
        (date(2026, 11, 30), 14, date(2028, 1, 30)),
        (date(2026, 5, 31), 60, date(2031, 5, 31)),
    ],
)
def test_month_end_arithmetic_is_the_same_in_python_and_in_the_database(
    document, lead, director, pdf, start, months, expected
):
    assert services.add_months(start, months) == expected
    in_effect(lead, director, document, pdf, day=start)
    set_period(lead, document, months)
    found = reading(document, today=start)
    assert found.next_review == expected


@pytest.mark.django_db
def test_month_end_arithmetic_also_applies_to_the_day_of_a_review(document, lead, director, pdf):
    version = in_effect(lead, director, document, pdf, day=date(2028, 1, 1))
    set_period(lead, document, 1)
    with at(date(2028, 1, 31)):
        review(director, document, version)
    assert reading(document, today=date(2028, 2, 1)).next_review == date(2028, 2, 29)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("offset", "code"),
    [
        (-2, "overdue"),
        (-1, "overdue"),
        (0, "due"),
        (1, "due"),
        (30, "due"),
        (31, "not_due"),
        (100, "not_due"),
    ],
)
def test_the_due_window_runs_from_today_to_thirty_days(document, lead, director, pdf, offset, code):
    """`offset` is the number of days from the day the state is read to the next review."""
    start = date(2026, 3, 10)
    in_effect(lead, director, document, pdf, day=start)
    set_period(lead, document, 6)
    next_review = services.add_months(start, 6)
    found = reading(document, today=next_review - timedelta(days=offset))
    assert found.next_review == next_review
    assert found.review_code == code
    due = selectors.review_due(
        selectors.with_review(
            selectors.with_current(Document.objects.all(), next_review - timedelta(days=offset)),
            next_review - timedelta(days=offset),
        )
    )
    assert (document.pk in {d.pk for d in due}) == (code != "not_due")


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_a_retired_or_retiring_document_has_no_next_review_and_no_state(
    document, lead, director, pdf, retired_in
):
    today = timezone.localdate()
    in_effect(lead, director, document, pdf, day=today - timedelta(days=400))
    set_period(lead, document, 6)
    assert reading(document).review_code == selectors.REVIEW_OVERDUE
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=today + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    found = reading(document)
    assert found.next_review is None and found.review_code == ""
    assert found.review_rank == date.max
    assert document.pk not in {
        d.pk
        for d in selectors.review_due(
            selectors.with_review(selectors.with_current(Document.objects.all(), today), today)
        )
    }


@pytest.mark.django_db
def test_a_retired_document_with_a_revision_needed_review_has_no_state(
    document, lead, director, pdf
):
    today = timezone.localdate()
    version = in_effect(lead, director, document, pdf, day=today - timedelta(days=30))
    set_period(lead, document, 12)
    review(director, document, version, REVISION, "Out of date.")
    assert reading(document).review_code == selectors.REVIEW_REVISION
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=today,
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    assert reading(document).review_code == ""


@pytest.mark.django_db
@pytest.mark.parametrize("stage", ["none", "draft", "in_review", "approved", "scheduled"])
def test_without_a_version_in_effect_there_is_no_next_review_and_no_state(
    document, lead, director, pdf, stage
):
    set_period(lead, document, 12)
    if stage != "none":
        version = upload(lead, document, pdf)
    if stage in {"in_review", "approved", "scheduled"}:
        submit(lead, document, version)
    if stage in {"approved", "scheduled"}:
        approve(director, document, version)
    if stage == "scheduled":
        schedule(lead, document, version, timezone.localdate() + timedelta(days=10))
    found = reading(document)
    assert found.current_id is None
    assert found.next_review is None and found.review_code == ""


# ------------------------------------------------------------------------------ database


def sign_review(signer, version, outcome=NO_CHANGE, note="", *, record_id=None, meaning="reviewed"):
    """A sign-off of a review of `version` (what services.review_version signs), with chosen
    differences from it."""
    document = Document.objects.get(pk=version.document_id)
    version = Version.objects.get(pk=version.pk)
    version.effective_from = version.effective_from or timezone.localdate()  # facts need a day
    with transaction.atomic():
        return signoffs.sign(
            signer=signer,
            meaning=meaning,
            record_type="documents.version",
            record_id=version.pk if record_id is None else record_id,
            facts=services.review_facts(document, version, outcome, note),
        )


def raw_review(document, version, sign_off, outcome=NO_CHANGE, note="", reviewed_on=None):
    with transaction.atomic():
        return Review.objects.create(
            document=document,
            version=version,
            outcome=outcome,
            note=note,
            reviewed_on=reviewed_on or timezone.localdate(),
            sign_off=sign_off,
        )


@pytest.mark.django_db
def test_a_review_row_is_written_once_and_cannot_be_changed_or_deleted(document, director, current):
    written = review(director, document, current, REVISION, "Out of date.")
    for sql in (
        "UPDATE documents_review SET note = 'changed' WHERE id = %s",
        "UPDATE documents_review SET outcome = 'no_change' WHERE id = %s",
        "UPDATE documents_review SET reviewed_on = reviewed_on + 1 WHERE id = %s",
        "DELETE FROM documents_review WHERE id = %s",
    ):
        with pytest.raises(DatabaseError, match="cannot be updated or deleted"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, [written.pk])
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            Review.objects.filter(pk=written.pk).update(note="changed")
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            written.delete()
    with pytest.raises(DatabaseError, match="cannot be updated or deleted"):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("DELETE FROM documents_review")
    assert fresh(written).note == "Out of date." and fresh(written).outcome == REVISION


@pytest.mark.django_db
def test_a_review_with_everything_in_order_is_accepted_by_the_database(document, director, current):
    sign_off = sign_review(director, current, REVISION, "Out of date.")
    row = raw_review(document, current, sign_off, REVISION, "Out of date.")
    assert row.pk


@pytest.mark.django_db
def test_the_database_refuses_a_version_of_another_document(
    document, lead, director, team, current, pdf
):
    other = new_document(lead, team, number="SOP-CHEM-099")
    foreign = in_effect(lead, director, other, pdf)
    sign_off = sign_review(director, foreign)
    with pytest.raises(DatabaseError, match="in effect on its day"):
        raw_review(document, foreign, sign_off)
    assert not Review.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("shift", ["before", "after_retired"])
def test_the_database_refuses_a_version_not_in_effect_on_the_day(
    document, lead, director, pdf, shift
):
    today = timezone.localdate()
    first = in_effect(lead, director, document, pdf, "1", day=today - timedelta(days=30))
    in_effect(lead, director, document, pdf, "2", day=today - timedelta(days=10))
    first = fresh(first)
    assert first.retired_on == today - timedelta(days=10)
    sign_off = sign_review(director, first)
    day = first.effective_from - timedelta(days=1) if shift == "before" else first.retired_on
    with pytest.raises(DatabaseError, match="in effect on its day"):
        raw_review(document, first, sign_off, reviewed_on=day)
    # The last day it was in effect is accepted.
    assert raw_review(
        document,
        first,
        sign_review(director, first),
        reviewed_on=first.retired_on - timedelta(days=1),
    ).pk


@pytest.mark.django_db
@pytest.mark.parametrize("stage", ["draft", "in_review", "approved", "scheduled"])
def test_the_database_refuses_a_version_that_is_not_approved_and_effective(
    document, lead, director, pdf, stage
):
    version = upload(lead, document, pdf)
    if stage != "draft":
        submit(lead, document, version)
    if stage in {"approved", "scheduled"}:
        approve(director, document, version)
    if stage == "scheduled":
        schedule(lead, document, version, timezone.localdate() + timedelta(days=2))
    with pytest.raises(DatabaseError, match="in effect on its day"):
        raw_review(document, fresh(version), sign_review(director, version))


@pytest.mark.django_db
@pytest.mark.parametrize("retired_in", [0, 5])
def test_the_database_refuses_a_review_of_a_retired_or_retiring_document(
    document, lead, director, current, retired_in
):
    sign_off = sign_review(director, current)
    services.retire_document(
        actor=lead,
        document=fresh(document),
        retired_on=timezone.localdate() + timedelta(days=retired_in),
        reason="No longer performed.",
        expected_revision=fresh(document).revision,
    )
    with pytest.raises(DatabaseError, match="in effect on its day"):
        raw_review(fresh(document), fresh(current), sign_off)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    ["approved_meaning", "other_record", "other_outcome", "other_note", "no_review_facts"],
)
def test_the_database_refuses_a_sign_off_that_is_not_this_review(
    document, lead, director, pdf, current, case
):
    other = in_effect(
        lead, director, new_document(lead, document.owner_team, number="SOP-CHEM-098"), pdf
    )
    if case == "approved_meaning":
        sign_off = sign_review(director, current, meaning="approved")
    elif case == "other_record":
        sign_off = sign_review(director, current, record_id=other.pk)
    elif case == "no_review_facts":
        with transaction.atomic():
            sign_off = signoffs.sign(
                signer=director,
                meaning="reviewed",
                record_type="documents.version",
                record_id=current.pk,
                facts={"document": {"number": "SOP-CHEM-012"}},
            )
    else:
        sign_off = sign_review(director, current, NO_CHANGE, "")
    outcome, note = NO_CHANGE, ""
    if case == "other_outcome":
        outcome, note = REVISION, "x"
        sign_off = sign_review(director, current, NO_CHANGE, "x")
    if case == "other_note":
        note = "A different note."
    with pytest.raises(DatabaseError, match="signed for its version as reviewed"):
        raw_review(document, current, sign_off, outcome, note)
    assert not Review.objects.exists()


@pytest.mark.django_db
def test_a_sign_off_is_used_by_one_review(document, director, current):
    sign_off = sign_review(director, current)
    raw_review(document, current, sign_off)
    with pytest.raises(IntegrityError):
        raw_review(document, current, sign_off)


@pytest.mark.django_db
def test_the_check_constraints_of_a_review(document, director, current):
    sign_off = sign_review(director, current, "unheard_of", "x")
    with pytest.raises(IntegrityError, match="document_review_outcome"):
        raw_review(document, current, sign_off, "unheard_of", "x")
    sign_off = sign_review(director, current, REVISION, "")
    with pytest.raises(IntegrityError, match="document_review_revision_noted"):
        raw_review(document, current, sign_off, REVISION, "")
    assert not Review.objects.exists()
    # A no change review may have no note.
    assert raw_review(document, current, sign_review(director, current)).note == ""


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("months", "accepted"),
    [(None, True), (0, False), (1, True), (60, True), (61, False), (-3, False)],
)
def test_the_database_bounds_the_review_period(document, months, accepted):
    if accepted:
        Document.objects.filter(pk=document.pk).update(review_months=months)
        assert fresh(document).review_months == months
    else:
        with pytest.raises(IntegrityError, match="document_review_months"):
            with transaction.atomic():
                Document.objects.filter(pk=document.pk).update(review_months=months)


def migrate(*target):
    call_command("migrate", *target, verbosity=0, interactive=False, stdout=StringIO())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kept", ["review_period", "review"])
def test_reversing_the_migration_is_refused_while_a_review_or_a_period_exists(
    module_on, lead, director, team, pdf, kept
):
    try:
        document = new_document(lead, team)
        if kept == "review_period":
            set_period(lead, document, 12)
        else:
            version = in_effect(lead, director, document, pdf)
            review(director, document, version)
        with pytest.raises(DatabaseError, match="cannot be reversed"):
            migrate("documents", "0001")
        # Later migrations have already reversed when the review guard refuses.
        kept_fields = Document.objects.values_list("number", "review_months")
        number, months = kept_fields.get(pk=document.pk)
        assert number == "SOP-CHEM-012"
        if kept == "review":
            assert Review.objects.filter(document_id=document.pk).count() == 1
        else:
            assert months == 12
    finally:
        migrate()


@pytest.mark.django_db(transaction=True)
def test_the_migration_reverses_and_applies_again_once_nothing_is_recorded(module_on, lead, team):
    try:
        new_document(lead, team)  # a document with no period and no review does not prevent it
        migrate("documents", "0001")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_name = 'documents_review'"
            )
            assert cursor.fetchone()[0] == 0
    finally:
        migrate()
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'document_review_%'")
        assert cursor.fetchone()[0] == 2
    assert Document.objects.count() == 1


# ------------------------------------------------------------------------------ concurrency


def in_thread(work):
    def run():
        try:
            return work()
        finally:
            connection.close()

    return run


def outcome_of(future):
    try:
        return future.result(timeout=30)
    except Exception as error:  # noqa: BLE001 - the test inspects which refusal it was
        return error


@pytest.fixture
def ready(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf)
    return fresh(document), version


@pytest.mark.django_db(transaction=True)
def test_two_reviews_at_once_write_one(ready, director, second_approver):
    document, version = ready
    barrier = threading.Barrier(2)

    def run(account):
        def work():
            barrier.wait(timeout=10)
            return services.review_version(
                actor=account,
                document=document,
                version_id=version.pk,
                outcome=NO_CHANGE,
                note="",
                expected_revision=document.revision,
                reason="Complete the periodic document review.",
            )

        return work

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(run(a))) for a in (director, second_approver)]
        results = [outcome_of(f) for f in futures]
    written = [r for r in results if isinstance(r, Review)]
    refused = [r for r in results if isinstance(r, ValidationError)]
    assert len(written) == 1 and len(refused) == 1, results
    assert "changed after you opened" in refused[0].messages[0]
    assert Review.objects.count() == 1
    assert SignOff.objects.filter(meaning="reviewed").count() == 1
    assert AuditEvent.objects.filter(action="document.reviewed").count() == 1
    assert fresh(document).revision == document.revision + 1


@pytest.mark.django_db(transaction=True)
def test_a_review_and_a_change_of_period_at_once_make_one_change(ready, lead, director):
    document, version = ready
    barrier = threading.Barrier(2)

    def review_it():
        barrier.wait(timeout=10)
        return services.review_version(
            actor=director,
            document=document,
            version_id=version.pk,
            outcome=NO_CHANGE,
            note="",
            expected_revision=document.revision,
            reason="Complete the periodic document review.",
        )

    def change_period():
        barrier.wait(timeout=10)
        return services.set_review_period(
            actor=lead,
            document=document,
            review_months=18,
            reason="Policy change.",
            expected_revision=document.revision,
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(review_it)), pool.submit(in_thread(change_period))]
        results = [outcome_of(f) for f in futures]
    refused = [r for r in results if isinstance(r, ValidationError)]
    assert len(refused) == 1 and "changed after you opened" in refused[0].messages[0], results
    assert fresh(document).revision == document.revision + 1
    # Exactly one of the two changes happened.
    assert Review.objects.count() + (fresh(document).review_months == 18) == 1


@pytest.mark.django_db(transaction=True)
def test_a_review_waits_for_a_retirement_and_is_refused_after_it(ready, lead, director):
    document, version = ready
    barrier = threading.Barrier(2)

    def review_it():
        barrier.wait(timeout=10)
        return services.review_version(
            actor=director,
            document=document,
            version_id=version.pk,
            outcome=NO_CHANGE,
            note="",
            expected_revision=document.revision,
            reason="Complete the periodic document review.",
        )

    def retire():
        barrier.wait(timeout=10)
        return services.retire_document(
            actor=lead,
            document=document,
            retired_on=timezone.localdate(),
            reason="No longer performed.",
            expected_revision=document.revision,
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(review_it)), pool.submit(in_thread(retire))]
        results = [outcome_of(f) for f in futures]
    assert sum(isinstance(r, ValidationError) for r in results) == 1, results
    assert fresh(document).revision == document.revision + 1


# ------------------------------------------------------------------------------ seed


@pytest.fixture
def seeded(db, monkeypatch, settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    monkeypatch.setenv("DEMO_PASSWORD", str(uuid4()))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", str(uuid4()))
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", verbosity=0, stdout=StringIO(), stderr=StringIO())


@pytest.mark.django_db
def test_the_demonstration_seed_shows_each_review_state(seeded):
    today = timezone.localdate()
    found = {
        d.number: d
        for d in selectors.with_review(selectors.with_current(Document.objects.all(), today), today)
    }
    assert found["FRM-SR-004"].review_code == selectors.REVIEW_OVERDUE
    assert found["FRM-SR-004"].review_months == 9 and found["FRM-SR-004"].last_review_on is None
    assert found["FRM-SR-004"].next_review < today
    glucose = found["SOP-CHEM-012"]
    assert glucose.review_code == selectors.REVIEW_REVISION and glucose.review_months == 24
    assert glucose.last_review_outcome == REVISION
    assert (today - glucose.last_review_on).days == 6
    assert list(
        Version.objects.filter(document=glucose).order_by("pk").values_list("label", "state")
    ) == [
        ("1", "approved"),
        ("2", "in_review"),
    ]
    privacy = found["POL-PRIV-001"]
    assert privacy.review_code == selectors.REVIEW_NOT_DUE and privacy.review_months == 12
    assert privacy.next_review == services.add_months(privacy.current_from, 12)
    for number in ("EXT-ANA-002", "SOP-MIC-003"):
        assert found[number].review_months is None and found[number].review_code == ""
    due = {d.number for d in selectors.review_due(found_queryset(today))}
    assert due == {"FRM-SR-004", "SOP-CHEM-012"}


def found_queryset(today):
    return selectors.with_review(selectors.with_current(Document.objects.all(), today), today)


@pytest.mark.django_db
def test_the_seeded_reviews_are_signed_and_intact(seeded):
    reviews = list(Review.objects.select_related("sign_off", "version", "document"))
    assert len(reviews) == 2
    assert {(r.document.number, r.outcome) for r in reviews} == {
        ("SOP-CHEM-012", REVISION),
        ("POL-PRIV-001", REVISION),
    }
    for row in reviews:
        sign_off = row.sign_off
        assert sign_off.meaning == "reviewed" and signoffs.intact(sign_off)
        assert sign_off.record_type == "documents.version" and sign_off.record_id == row.version_id
        assert sign_off.signed_by.username == "demo_technical"
        assert row.note
        assert signoffs.signed(sign_off)["record"]["review"]["note"] == row.note
    privacy = next(r for r in reviews if r.document.number == "POL-PRIV-001")
    assert privacy.version.label == "1"
    assert (timezone.localdate() - privacy.reviewed_on).days == 45
