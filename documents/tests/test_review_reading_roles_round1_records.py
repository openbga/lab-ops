"""Attribution, rollback and outbound records for role-based reading on synthetic accounts."""

import json
import logging

import pytest

from accounts.tests.test_confirm_identity import account_change
from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from jobs.models import Notice

from .conftest import PASSWORD
from .test_reading_requests import release
from .test_reading_roles import assign_role, group_of, http_for
from .test_reading_roles_pages import url
from .test_reviews import fresh, new_document

pytestmark = pytest.mark.django_db


def test_role_changes_record_only_their_own_facts_and_send_no_notice(
    module_on,
    lead,
    director,
    team,
    pdf,
    make_user,
    caplog,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    document = new_document(lead, team, number="SOP-REVIEW-RECORDS")
    day = services.laboratory_today()
    version = release(lead, director, document, pdf, "1", day)
    initial = make_user("initial-reader", "account_manager")
    later = make_user("rotation-reader", "client_services")
    owner = make_user("account-owner", "admin", is_staff=True, is_superuser=True)
    supervisor = http_for(lead)
    administration = http_for(owner)
    notice_count = Notice.objects.count()
    caplog.set_level(logging.INFO, logger="lab_ops.request")
    caplog.clear()
    reason = "Synthetic rotation moved to another desk."
    assign_reason = "This role uses the documented procedure."
    with django_capture_on_commit_callbacks(execute=True):
        assigned = supervisor.post(
            url("reading-assign", document.pk),
            {
                "reason": assign_reason,
                "role": "account_manager",
                "expected_revision": fresh(document).revision,
            },
        )
        assert assigned.status_code == 302
        assignment = ReadingAssignment.objects.get(document=document)
        changed = account_change(
            administration,
            later,
            groups=[group_of("client_services").pk, group_of("account_manager").pk],
        )
        assert changed.status_code == 302
        removed = supervisor.post(
            url("reading-remove", document.pk, assignment.pk),
            {"reason": reason, "expected_revision": fresh(document).revision},
        )
        assert removed.status_code == 302

    events = AuditEvent.objects.filter(
        object_type="documents.document",
        object_id=str(document.pk),
        action__startswith="document.reading_",
    )
    payload = {
        "assignment": assignment.pk,
        "team": None,
        "person": None,
        "role": "account_manager",
        "name": "Account manager",
    }
    common = {"version": version.pk, "asked_on": day.isoformat()}
    assert events.count() == 4
    for response, action, actor, before, after, why in [
        (assigned, "assigned", lead, {}, payload, assign_reason),
        (
            assigned,
            "asked",
            lead,
            {},
            {**common, "because": "assigned", "people": [initial.pk], "assignment": assignment.pk},
            assign_reason,
        ),
        (
            changed,
            "asked",
            owner,
            {},
            {**common, "because": "role", "people": [later.pk], "roles": ["account_manager"]},
            reading.READING_DELIVERY_REASON,
        ),
        (removed, "unassigned", lead, payload, {}, reason),
    ]:
        event = events.get(
            action=f"document.reading_{action}", request_ref=response["X-Request-ID"]
        )
        assert (event.actor_id, event.before, event.after, event.reason) == (
            actor.pk,
            before,
            after,
            why,
        )
    assert set(
        ReadingRequest.objects.filter(version=version).values_list("person_id", flat=True)
    ) == {initial.pk, later.pk}

    assert any(record.name == "lab_ops.request" for record in caplog.records)
    recorded = json.dumps(list(events.values("before", "after", "reason")))
    for marker in (
        PASSWORD,
        initial.password,
        later.password,
        initial.email,
        later.email,
        document.number,
        document.title,
    ):
        assert marker not in recorded
        assert marker not in caplog.text
    assert reason not in caplog.text
    assert not mailoutbox
    assert Notice.objects.count() == notice_count


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("side", ["account", "group"])
def test_role_membership_and_reading_requests_roll_back_together(
    module_on, lead, director, team, pdf, make_user, monkeypatch, side
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign_role(lead, document, "account_manager")
    group = group_of("account_manager")
    recipient = make_user("recipient", "client_services")
    original = reading.record_event

    def unavailable_audit(**kwargs):
        original(**kwargs)
        if kwargs["action"] == "document.reading_asked":
            raise RuntimeError("Synthetic audit interruption")

    def give():
        if side == "account":
            recipient.groups.add(group)
        else:
            group.user_set.add(recipient)

    with monkeypatch.context() as patch:
        patch.setattr(reading, "record_event", unavailable_audit)
        with pytest.raises(RuntimeError, match="Synthetic audit interruption"):
            give()

    assert not recipient.groups.filter(pk=group.pk).exists()
    assert not ReadingRequest.objects.filter(version=version, person=recipient).exists()
    assert not AuditEvent.objects.filter(action="document.reading_asked").exists()
    give()
    assert recipient.groups.filter(pk=group.pk).exists()
    assert (
        ReadingRequest.objects.get(version=version, person=recipient).asked_on
        == services.laboratory_today()
    )
    event = AuditEvent.objects.get(action="document.reading_asked")
    assert event.actor_id == recipient.pk
    assert event.after["people"] == [recipient.pk]
    assert event.reason == reading.ROLE_GIVEN_WITHOUT_ACTOR
