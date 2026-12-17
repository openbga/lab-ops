"""Only a current assignment with client access can generate an agreement reminder."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from agreements import services
from agreements.models import Outcome
from due import sources
from due.models import Reminder, ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from due.tests.links import assert_work_link
from jobs import outbox
from jobs.models import Notice, NotSentReason
from region_access.models import RegionPolicy
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.usefixtures("module_on")


@pytest.fixture
def add_agreement(manager, organization, pdf):
    def add(person, title="Client contact agreement"):
        return services.create(
            actor=manager,
            client=organization,
            expected_revision=organization.revision,
            title=title,
            starts_on=timezone.localdate() - timedelta(days=30),
            reviewer=person,
            review_due_on=timezone.localdate() - timedelta(days=1),
            files=[pdf],
        )

    return add


def _panel(client, actor, organization):
    client.force_login(actor)
    response = client.get(reverse("clients:client-detail", args=[organization.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _numbers(actor, **filters):
    return {
        row["number"]
        for row in sources.items(sources.scope_for(actor, **filters), overdue=True)
        if row["kind"] == "agreement-review"
    }


def test_client_summarizes_only_readable_agreements(
    client, organization, manager, tech, lead, module_on, add_agreement
):
    assert "No agreements" in _panel(client, manager, organization)
    assert "agreements-heading" not in _panel(client, tech, organization)
    own = add_agreement(tech)
    newer = [add_agreement(lead, f"Desk {n}") for n in range(5)]
    body = _panel(client, manager, organization)
    listing = reverse("agreements:client-list", args=[organization.pk])
    create = reverse("agreements:client-create", args=[organization.pk])
    assert listing in body and create in body and "Agreements (6)" in body
    assert own.number not in body and all(item.number in body for item in newer)
    mine = _panel(client, tech, organization)
    assert own.number in mine and "Agreements (1)" in mine
    assert listing not in mine and create not in mine
    assert all(item.number not in mine for item in newer)
    organization.is_active = False
    organization.save()
    inactive = _panel(client, manager, organization)
    assert create not in inactive and newer[-1].number in inactive
    module_on.is_enabled = False
    module_on.save()
    assert "agreements-heading" not in _panel(client, manager, organization)


def test_reviewer_can_finish_or_reschedule_the_work(
    client, add_agreement, manager, tech, lead, admin
):
    contract = add_agreement(tech)
    team = Team.objects.create(slug="office", name="Office")
    TeamMembership.objects.create(team=team, user=tech)
    expected = {contract.number}
    assert _numbers(tech) == expected
    assert _numbers(manager) == _numbers(lead, supervising=True) == set()
    assert _numbers(admin, supervising=True) == _numbers(admin, team=team) == expected
    client.force_login(tech)
    work = client.get(reverse("due:work"), {"kind": "agreement-review"})
    link = reverse("agreements:detail", args=[contract.pk])
    assert work.status_code == 200
    assert_work_link(work, link, contract.number)
    contract = services.review(
        actor=tech,
        agreement=contract,
        expected_revision=contract.revision,
        reviewed_on=timezone.localdate(),
        outcome=Outcome.CHANGES,
        note="Confirm the office contact.",
        next_due_on=timezone.localdate() + timedelta(days=2),
    )
    assert not _numbers(tech)
    work = client.get(reverse("due:work"), {"kind": "agreement-review"})
    assert contract.number in work.content.decode()
    services.review(
        actor=tech,
        agreement=contract,
        expected_revision=contract.revision,
        reviewed_on=timezone.localdate(),
        outcome=Outcome.ACCEPTED,
        note="Office contact confirmed.",
    )
    work = client.get(reverse("due:work"), {"kind": "agreement-review"})
    assert contract.number not in work.content.decode()


@pytest.mark.parametrize("change", ["lost_client", "reassigned", "reviewed", "ended", "disabled"])
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_reminder_rechecks_scope_and_current_work(
    add_agreement, manager, tech, admin, change, module_on
):
    contract = add_agreement(tech)
    ReminderPolicy.objects.create(ahead_days=3, repeat_days=2)
    assert notice_reminders()["notices"] == 1
    assert notice_reminders()["notices"] == 0
    marker = Reminder.objects.get(kind="agreement-review", identity=str(contract.pk))
    notice = Notice.objects.get(topic=TOPIC, object_id=marker.pk)
    assert notice.recipient_id == tech.pk
    options = {"agreement": contract, "expected_revision": contract.revision}
    if change == "lost_client":
        RegionPolicy.objects.create(is_enabled=True)
    elif change == "reassigned":
        services.edit(
            actor=manager,
            **options,
            title=contract.title,
            starts_on=contract.starts_on,
            reviewer=admin,
            review_due_on=contract.review_due_on,
            reason="Review coverage changed.",
        )
        assert _numbers(admin) == {contract.number}
    elif change == "reviewed":
        services.review(
            actor=tech,
            **options,
            reviewed_on=timezone.localdate(),
            outcome=Outcome.ACCEPTED,
            note="Contact details still apply.",
        )
    elif change == "disabled":
        module_on.is_enabled = False
        module_on.save()
    else:
        services.end(actor=manager, **options, reason="Office closed.")
    assert not _numbers(tech)
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
