"""Recurring declarations follow the current personnel relationship at every change."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404

from accounts.models import User
from core.models import AuditEvent, RecordRevision
from documents.tests.test_concurrency import in_thread, outcome
from training.declarations import selectors, services, signing
from training.declarations.models import DeclarationAssignment, DeclarationReview
from training.personnel.services import set_supervisor
from training.selectors import people

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
FACTS = {
    "title": "Dispatch impartiality",
    "statement": "I disclose interests when reviewing supplier offers.",
    "repeat_months": 12,
    "first_due_on": date(2030, 4, 30),
}


def issue(actor, *recipients, **changes):
    return services.assign(actor=actor, people=recipients, **(FACTS | changes))


def sign(item, disclosure="", reason=""):
    return signing.sign(
        actor=item.person,
        assignment=item,
        expected_revision=item.revision,
        shown_digest=signing.preview(item, item.person)["digest"],
        proof=None,
        has_interest=bool(disclosure),
        disclosure=disclosure,
        reason=reason,
    )


def review(actor, item, response, note="Ask another coordinator to compare offers."):
    return services.review(
        actor=actor, assignment=item, expected_revision=item.revision, response=response, note=note
    )


def stop(actor, item, reason="Updated wording."):
    return services.stop(
        actor=actor, assignment=item, expected_revision=item.revision, reason=reason
    )


def test_issue_separately_and_reissue_after_stopping(admin, tech, lead):
    batch = issue(admin, tech, lead, repeat_months=1200, title=" Dispatch impartiality ")
    assert {item.person for item in batch} == {tech, lead}
    for item in batch:
        assert item.number == f"DEC-{item.pk:06d}" and item.title == FACTS["title"]
        assert item.next_due_on == item.first_due_on == FACTS["first_due_on"]
        assert item.repeat_months == 1200 and item.created_by == admin and item.revision == 1
        assert not item.responses.exists()
    original = selectors.records(tech).get()
    with pytest.raises(ValidationError, match="active declaration"):
        issue(admin, admin, tech, title=FACTS["title"].upper())
    assert DeclarationAssignment.objects.count() == 2
    for invalid in ("  ", "x" * 2001):
        with pytest.raises(ValidationError):
            stop(admin, original, invalid)
    stopped = stop(admin, original)
    assert stopped.stopped_by == admin and stopped.stopped_at and stopped.revision == 2
    with pytest.raises(ValidationError, match="changed"):
        stop(admin, original)
    with pytest.raises(ValidationError, match="stopped"):
        stop(admin, stopped)
    (replacement,) = issue(admin, tech, statement="I report supplier interests promptly.")
    assert replacement.pk != stopped.pk
    assert replacement.repeat_months == 12 and stopped.statement == FACTS["statement"]
    assert selectors.records(tech).count() == 2
    assert selectors.records(lead).get().stopped_at is None


def test_invalid_batches_and_lost_access_leave_nothing(admin, tech, lead, portal, make_user):
    machine = User.objects.create_user("machine", is_machine=True, is_active=False)
    former = make_user("former", "technical", is_active=False)
    for invalid in (
        [],
        [tech, tech],
        [tech, None],
        [tech, machine],
        [tech, former],
        [tech, portal],
        [User(pk=i) for i in range(1, 102)],
    ):
        with pytest.raises(ValidationError):
            issue(admin, *invalid)
    for changes in (
        {"title": " "},
        {"title": "x" * 161},
        {"statement": "\x00"},
        {"statement": "x" * 4001},
        {"repeat_months": True},
        {"repeat_months": 0},
        {"repeat_months": 1201},
        {"first_due_on": "2030-04-30"},
    ):
        with pytest.raises(ValidationError):
            issue(admin, tech, **changes)
    for actor in (tech, lead, portal, machine, former):
        assert not selectors.can_assign(actor)
        with pytest.raises(PermissionDenied):
            issue(actor, tech)
    assert not selectors.assignees(admin).filter(pk__in=[machine.pk, former.pk, portal.pk]).exists()
    assert not DeclarationAssignment.objects.exists()


def test_audit_failure_rolls_back_entire_batch(admin, tech, lead, monkeypatch):
    saved = services.record_event

    def fail_second(**kwargs):
        if DeclarationAssignment.objects.count() == 2:
            raise RuntimeError("Audit unavailable")
        saved(**kwargs)

    monkeypatch.setattr(services, "record_event", fail_second)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        issue(admin, lead, tech)
    assert not DeclarationAssignment.objects.exists()
    assert not AuditEvent.objects.filter(action="training.declaration_assigned").exists()
    assert not RecordRevision.objects.filter(family=signing.KIND).exists()


def test_supervision_role_and_switch_stay_live(admin, lead, tech, make_user, module_on):
    other = make_user("other", "supervisor")
    set_supervisor(
        actor=admin, person=tech, supervisor=lead, expected_revision=0, reason="New team."
    )
    assert selectors.assignees(lead).get() == tech
    with pytest.raises(PermissionDenied):
        issue(lead, tech, admin)
    (item,) = issue(lead, tech)
    assert (
        selectors.records(tech).get() == item and not selectors.records(tech, manage=True).exists()
    )
    assert selectors.can_review(lead, item)
    old_rows, old_choices = selectors.records(lead), selectors.assignees(lead)
    set_supervisor(
        actor=admin, person=tech, supervisor=other, expected_revision=1, reason="Transfer."
    )
    assert not old_rows.exists() and not old_choices.exists()
    for actor in (tech, lead):
        assert not selectors.can_review(actor, item)
        with pytest.raises(PermissionDenied):
            stop(actor, item)
    rows = selectors.records(other)
    other.groups.clear()
    assert not rows.exists()
    with pytest.raises(PermissionDenied):
        stop(other, item)
    rows = selectors.records(admin)
    module_on.is_enabled = False
    module_on.save()
    assert not rows.exists() and not selectors.can_assign(admin)
    with pytest.raises(Http404):
        stop(admin, item)
    with pytest.raises(Http404):
        issue(admin, tech)


def test_reviews_survive_new_signatures_departure_and_stopping(admin, tech, lead):
    (item,) = issue(admin, tech)
    first = sign(item, "I advise a supplier.")
    latest = sign(first.assignment, reason="I no longer advise this supplier.")
    with pytest.raises(ValidationError, match="changed"):
        review(admin, first.assignment, first)
    with pytest.raises(ValidationError, match="no disclosed interest"):
        review(admin, latest.assignment, latest)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    assert not selectors.records(tech).exists()
    assert (
        people(admin).filter(pk=tech.pk).exists() and not people(lead).filter(pk=tech.pk).exists()
    )
    stopped = stop(admin, latest.assignment)
    for invalid in (" ", "x" * 2001):
        with pytest.raises(ValidationError):
            review(admin, stopped, first, invalid)
    receipt = review(admin, stopped, first)
    assert receipt.response == first and receipt.reviewed_by == admin and receipt.reviewed_at
    stopped.refresh_from_db()
    assert stopped.revision == 5 and stopped.stopped_at
    with pytest.raises(ValidationError, match="already been reviewed"):
        review(admin, stopped, first)
    events = AuditEvent.objects.filter(object_type=item._meta.label_lower, object_id=str(item.pk))
    assert [event.action for event in events] == [
        f"training.declaration_{action}"
        for action in ["assigned", "signed", "signed", "stopped", "reviewed"]
    ]
    for number, event in enumerate(events, 1):
        assert event.before == ({"revision": number - 1} if number > 1 else {})
        assert event.after == {"revision": number} and not event.reason
    assert (
        RecordRevision.objects.get(family=signing.KIND, record_id=item.pk, number=5).reason
        == receipt.note
    )


def test_review_requires_another_manager_and_the_exact_signed_response(
    admin, tech, lead, monkeypatch
):
    (original,) = issue(admin, admin)
    response = sign(original, "Supplier adviser.")
    assert not selectors.can_review(admin, response.assignment)
    for actor in (admin, lead):
        with pytest.raises(PermissionDenied):
            review(actor, response.assignment, response)
    (other,) = issue(admin, tech)
    with pytest.raises(Http404):
        review(admin, other, response)
    second = sign(other, "Vendor coordinator.")
    monkeypatch.setattr(signing, "intact", lambda entry: False)
    with pytest.raises(ValidationError, match="verified"):
        review(admin, second.assignment, second)
    assert not DeclarationReview.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["issue", "review"])
def test_concurrent_batches_and_reviews_commit_once(operation, admin, lead, tech):
    start = Barrier(2)
    if operation == "review":
        set_supervisor(
            actor=admin, person=tech, supervisor=lead, expected_revision=0, reason="New team."
        )
        response = sign(issue(admin, tech)[0], "Supplier adviser.")

    def work(actor):
        start.wait(timeout=10)
        if operation == "issue":
            return issue(admin, *([tech, lead] if actor == admin else [lead, tech]))
        return review(actor, response.assignment, response)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(lambda who=who: work(who))) for who in (admin, lead)]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(value, ValidationError) for value in results) == 1, results
    if operation == "issue":
        assert DeclarationAssignment.objects.count() == 2
        assert RecordRevision.objects.filter(family=signing.KIND).count() == 2
    else:
        assert DeclarationReview.objects.count() == 1
        assert DeclarationAssignment.objects.get().revision == 3
