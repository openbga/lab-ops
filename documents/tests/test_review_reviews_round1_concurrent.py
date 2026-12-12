"""Concurrent saves from a shared revision, using independent PostgreSQL transactions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import partial
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Review, ReviewOutcome

from .conftest import grant
from .test_concurrency import in_thread
from .test_reviews import approve, at, fresh, in_effect, new_document, schedule, submit, upload

pytestmark = pytest.mark.django_db(transaction=True)


def backend_pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def wait_for_blocker(blocked_pid, owner_pid):
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_blocking_pids(%s)", [blocked_pid])
            if owner_pid in cursor.fetchone()[0]:
                return
            sleep(0.01)
    pytest.fail("The second transaction did not wait for the first transaction")


def with_overlapping_transactions(first, second, while_waiting=None):
    """Commit the first save only once PostgreSQL sees it blocking the second."""
    release = Event()
    owner = Queue()
    waiter = Queue()

    def hold_first_commit():
        with transaction.atomic():
            result = first()
            owner.put(backend_pid())
            assert release.wait(timeout=20)
        return result

    def submit_second_save():
        waiter.put(backend_pid())
        return second()

    with ThreadPoolExecutor(2) as pool:
        try:
            holding = pool.submit(in_thread(hold_first_commit))
            owner_pid = owner.get(timeout=15)
            waiting = pool.submit(in_thread(submit_second_save))
            wait_for_blocker(waiter.get(timeout=15), owner_pid)
            if while_waiting:
                while_waiting()
        finally:
            release.set()
        holding.result(timeout=15)
        with pytest.raises(ValidationError) as refusal:
            waiting.result(timeout=15)
    return refusal.value.messages


def sign(actor, document, version):
    return services.review_version(
        actor=actor,
        document=document,
        version_id=version.pk,
        outcome=ReviewOutcome.REVISION_NEEDED,
        note=f"Clarify the sample form, per {actor.username}.",
        password_hash=actor.password,
        expected_revision=document.revision,
        reason="Complete the periodic document review.",
    )


@pytest.mark.parametrize("other_save", ["review", "period", "retirement", "replacement"])
@pytest.mark.parametrize("review_first", [True, False], ids=["review-first", "other-first"])
def test_conflicting_saves_commit_one_attributed_change(
    module_on, lead, director, team, pdf, make_user, other_save, review_first
):
    today = timezone.localdate()
    doc = new_document(lead, team)
    version = in_effect(lead, director, doc, pdf, day=today - timedelta(days=1))
    reviewer = grant(make_user("second-reviewer", "technical"), "approve_procedures")
    replacement = None
    if other_save == "replacement":
        replacement = upload(lead, doc, pdf, label="2")
        submit(lead, doc, replacement)
        approve(director, doc, replacement)
    doc = fresh(doc)
    args = {"actor": lead, "document": doc, "expected_revision": doc.revision}
    other_actor = lead
    if other_save == "review":
        other_actor = reviewer
        other = partial(sign, reviewer, doc, version)
        other_action = "document.reviewed"
    elif other_save == "period":
        other = partial(services.set_review_period, **args, review_months=6, reason="Six months.")
        other_action = "document.review_period_set"
    elif other_save == "retirement":
        other = partial(services.retire_document, **args, retired_on=today, reason="Superseded.")
        other_action = "document.retired"
    else:
        other = partial(
            services.schedule_version,
            **args,
            version_id=replacement.pk,
            effective_from=today,
            reason="Bring the replacement into effect.",
        )
        other_action = "document.version_scheduled"
    primary = partial(sign, director, doc, version)
    events = AuditEvent.objects.filter(object_type="documents.document", object_id=str(doc.pk))
    previous_events = set(events.values_list("pk", flat=True))
    first, second = (primary, other) if review_first else (other, primary)
    messages = with_overlapping_transactions(first, second)

    assert messages == [services.STALE]
    event = events.exclude(pk__in=previous_events).get()
    assert event.actor_id == (director.pk if review_first else other_actor.pk)
    assert event.action == ("document.reviewed" if review_first else other_action)
    assert fresh(doc).revision == doc.revision + 1
    assert fresh(doc).review_months == (6 if event.action == "document.review_period_set" else None)
    assert fresh(doc).retired_on == (today if event.action == "document.retired" else None)
    old_end = today if event.action in ("document.retired", "document.version_scheduled") else None
    assert fresh(version).retired_on == old_end
    if replacement:
        assert fresh(replacement).effective_from == (
            today if event.action == "document.version_scheduled" else None
        )

    signatures = SignOff.objects.filter(meaning="reviewed")
    if event.action == "document.reviewed":
        review = Review.objects.get()
        signature = signatures.get()
        assert review.version_id == version.pk
        assert signature.pk == review.sign_off_id == event.after["sign_off"]
        assert signature.signed_by_id == event.actor_id
        assert review.pk == event.after["review"]
        assert signoffs.signed(signature)["record"]["review"] == {
            "outcome": ReviewOutcome.REVISION_NEEDED,
            "note": f"Clarify the sample form, per {event.actor.username}.",
            "review_months": None,
        }
        assert signoffs.intact(signature)
        assert "note" not in event.after
    else:
        assert not signatures.exists()
        assert not Review.objects.exists()


def test_waiting_review_rechecks_scheduled_version_after_midnight(
    module_on, lead, director, team, pdf, monkeypatch
):
    """The calendar alone changes the version while the reviewer waits for the document."""
    first_day = date(2028, 1, 25)
    next_day = first_day + timedelta(days=1)
    doc = new_document(lead, team)
    old = in_effect(lead, director, doc, pdf, day=first_day)
    with at(first_day):
        new = upload(lead, doc, pdf, label="2")
        submit(lead, doc, new)
        approve(director, doc, new)
        schedule(lead, doc, new, next_day)
    doc = fresh(doc)
    events = AuditEvent.objects.count()
    day = [first_day]
    # The laboratory's day of any moment, the signature's included (adapted in round 3: the
    # review is of the day of its signature).
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: day[0])

    def unchanged_period():
        return services.set_review_period(
            actor=lead,
            document=doc,
            review_months=None,
            reason="Keep current schedule.",
            expected_revision=doc.revision,
        )

    def midnight():
        day[0] = next_day

    messages = with_overlapping_transactions(
        unchanged_period, partial(sign, director, doc, old), while_waiting=midnight
    )
    assert messages == [services.REVIEW_NOT_IN_EFFECT]
    assert fresh(doc).revision == doc.revision
    assert AuditEvent.objects.count() == events
    assert not Review.objects.exists()
    assert not SignOff.objects.filter(meaning="reviewed").exists()

    with at(next_day):
        successful = sign(director, doc, new)
    assert (successful.version_id, successful.reviewed_on) == (new.pk, next_day)
    assert AuditEvent.objects.get(action="document.reviewed").after["review"] == successful.pk
