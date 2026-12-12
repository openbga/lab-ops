from datetime import date

import pytest
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core import history, modules
from core.models import AuditEvent
from management_reviews import services
from management_reviews.history import ACTION_FAMILY, REVIEW_FAMILY
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db

MEETING = {
    "title": "Client directory handover meeting",
    "held_on": date(2026, 1, 20),
    "starts_on": date(2025, 12, 1),
    "ends_on": date(2025, 12, 31),
    "participants": "Example coordinator and service lead",
    "minutes": "The attendees reviewed the handover dates.",
    "decisions": "The service lead will check the directory.",
}
DUE = date(2026, 2, 5)
DESCRIPTION = "Check the client directory handover."


@pytest.fixture
def records(module_on, lead, tech):
    review = services.create_review(actor=lead, **MEETING)
    action = services.add_action(
        actor=lead,
        review=review,
        expected_revision=review.revision,
        description=DESCRIPTION,
        owner=tech,
        due_on=DUE,
    )
    return review, action


def _url(route, family, record):
    return reverse(f"record_history:{route}", args=[family, record.pk])


def _verify_routes(client, records, expected):
    for family, record in zip((REVIEW_FAMILY, ACTION_FAMILY), records, strict=True):
        assert client.get(_url("detail", family, record)).status_code == expected
        assert client.post(_url("print", family, record)).status_code == expected
        assert client.post(_url("csv", family, record)).status_code == expected


def test_review_correction_is_attributed_and_exported(client, records, lead, admin):
    review, _ = records
    minutes = "The attendees set the order of the handover checks."
    reason = "The first entry omitted the sequence."
    lead.first_name = "Example coordinator"
    lead.save(update_fields=["first_name"])
    services.update_review(
        actor=lead,
        review=review,
        expected_revision=review.revision,
        reason=reason,
        **(MEETING | {"minutes": minutes}),
    )

    saved = history.read_history(admin, REVIEW_FAMILY, review.pk)
    assert not saved.incomplete
    first, correction = saved.revisions
    assert (first.number, first.action) == (1, "Created")
    assert (correction.number, correction.action) == (2, "Corrected")
    assert correction.actor == lead.first_name
    assert correction.reason == reason
    assert correction.changes == (history.Change("Minutes", MEETING["minutes"], minutes),)
    assert DESCRIPTION not in str(saved)
    assert {change.field for change in saved.current} == {
        "Title",
        "Held on",
        "Period start",
        "Period end",
        "Participants",
        "Minutes",
        "Decisions",
        "Created at",
        "Created by ID",
    }

    client.force_login(admin)
    for route, kind in (("print", "html"), ("csv", "csv")):
        response = client.post(_url(route, REVIEW_FAMILY, review))
        assert response.status_code == 200
        contents = b"".join(response.streaming_content).decode("utf-8-sig")
        assert all(text in contents for text in (minutes, MEETING["minutes"], reason))
        assert AuditEvent.objects.filter(
            action="record_history.exported",
            actor=admin,
            object_type=review._meta.label_lower,
            object_id=str(review.pk),
            after__family=REVIEW_FAMILY,
            after__format=kind,
        ).exists()
    assert history.read_history(admin, REVIEW_FAMILY, review.pk) == saved


def test_action_history_keeps_previous_owner_and_completion_after_correction(
    records, lead, tech, make_user
):
    review, action = records
    next_owner = make_user("next_owner", "technical")
    services.update_action(
        actor=lead,
        action=action,
        expected_revision=action.revision,
        description=DESCRIPTION,
        owner=next_owner,
        due_on=DUE,
        reason="The next owner has the updated directory.",
    )
    action.refresh_from_db()
    completion = services.complete_action(
        actor=next_owner,
        action=action,
        expected_revision=action.revision,
        outcome="The handover list was checked.",
    )
    services.complete_action(
        actor=lead,
        action=completion,
        expected_revision=completion.revision,
        outcome="The handover list and service names were checked.",
        reason="The first outcome omitted the service names.",
    )

    saved = history.read_history(lead, ACTION_FAMILY, action.pk)
    assert not saved.incomplete
    assert [entry.action for entry in saved.revisions] == [
        "Created",
        "Corrected",
        "Completed",
        "Outcome corrected",
    ]
    assert saved.revisions[1].changes == (
        history.Change("Owner ID", str(tech.pk), str(next_owner.pk)),
    )
    assert saved.revisions[2].actor == next_owner.username
    assert saved.revisions[3].actor == lead.username
    assert [change.field for change in saved.revisions[3].changes] == ["Outcome"]
    current = {change.field: change.after for change in saved.current}
    assert current["Management review"] == review.number
    assert current["Completed by ID"] == str(next_owner.pk)
    assert current["Completed at"] == completion.completed_at.isoformat()
    assert MEETING["minutes"] not in str(saved)


def test_actions_do_not_convey_review_or_action_history(client, records, lead, tech, make_user):
    _, action = records
    client.force_login(tech)
    _verify_routes(client, records, 403)

    next_owner = make_user("next_owner", "client_services")
    services.update_action(
        actor=lead,
        action=action,
        expected_revision=action.revision,
        description=DESCRIPTION,
        owner=next_owner,
        due_on=DUE,
        reason="Handed over to client services.",
    )
    _verify_routes(client, records, 403)
    client.force_login(next_owner)
    _verify_routes(client, records, 403)
    assert not AuditEvent.objects.filter(action="record_history.exported").exists()


def test_withdrawal_is_preserved_in_action_history(records, lead):
    _, action = records
    reason = "The service lead already recorded this follow-up."
    withdrawn = services.withdraw_action(
        actor=lead, action=action, expected_revision=action.revision, reason=reason
    )

    saved = history.read_history(lead, ACTION_FAMILY, action.pk)
    assert not saved.incomplete
    entry = saved.revisions[-1]
    assert entry.action == "Withdrawn"
    assert entry.reason == reason
    changes = {change.field: change.after for change in entry.changes}
    assert changes == {
        "Withdrawn at": withdrawn.withdrawn_at.isoformat(),
        "Withdrawn by ID": str(lead.pk),
        "Withdrawal reason": reason,
    }


def test_revoked_every_region_grant_ends_history_access(client, records, lead, admin):
    RegionPolicy.objects.create(is_enabled=True)
    grant = RegionGrant.objects.create(user=lead, granted_by=admin)
    client.force_login(lead)
    for family, record in zip((REVIEW_FAMILY, ACTION_FAMILY), records, strict=True):
        assert client.get(_url("detail", family, record)).status_code == 200

    grant.revoked_by = admin
    grant.revoked_at = timezone.now()
    grant.save(update_fields=["revoked_by", "revoked_at"])
    _verify_routes(client, records, 403)
    with pytest.raises(PermissionDenied):
        history.read_history(lead, ACTION_FAMILY, records[1].pk)


def test_switch_off_hides_both_histories(client, module_on, records, lead, admin):
    modules.set_enabled(
        actor=admin,
        key=module_on.key,
        enabled=False,
        expected_revision=module_on.revision,
        reason="Finish the example configuration check.",
    )
    client.force_login(lead)
    _verify_routes(client, records, 404)
    for family, record in zip((REVIEW_FAMILY, ACTION_FAMILY), records, strict=True):
        with pytest.raises(Http404):
            history.read_history(lead, family, record.pk)
