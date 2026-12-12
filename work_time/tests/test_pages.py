"""Time through ordinary ticket access, the composer, corrections and setup."""

from datetime import timedelta

import pytest
from django.urls import reverse

from desk.models import ServiceRequest
from desk.tests import conftest as fixtures
from desk.tests.test_contract import new_request
from desk.tests.test_pages import detail_url, post_entry
from work_time import policy, services
from work_time.models import TimeEntry

pytestmark = pytest.mark.django_db

agent = fixtures.agent
make_user = fixtures.make_user
group = fixtures.group
category = fixtures.category
clinic = fixtures.clinic
clinic_portal = fixtures.clinic_portal
join = fixtures.join
quality = fixtures.quality


@pytest.fixture
def admin(make_user):
    return make_user("time_admin", "admin")


@pytest.fixture
def ticket(admin, category):
    return new_request(admin, category)


def test_calendar_shortcuts_use_the_performing_laboratory(client, ticket, agent):
    from locations.models import PerformingLaboratory

    PerformingLaboratory.objects.create(name="West", code="WEST")
    ticket.laboratory.timezone = "Pacific/Kiritimati"
    ticket.laboratory.save()
    client.force_login(agent)
    for page in (detail_url(ticket), reverse("work_time:add", args=[ticket.pk])):
        response = client.get(page)
        assert b'data-vr-time-zone="Pacific/Kiritimati"' in response.content
    assert response.context["form"].initial["worked_on"] == services.today(ticket)


def test_record_and_correct_with_history(client, ticket, agent, admin, make_user):
    client.force_login(agent)
    add = reverse("work_time:add", args=[ticket.pk])
    day = services.today(ticket)
    assert client.get(add).context["form"].initial["worked_on"] == day
    data = dict(expected_revision=ticket.revision, worked_on=day, minutes=35, work_note="Call")
    result = client.post(add, dict(data, person=admin.pk, list="view=all"))
    assert result.url == detail_url(ticket) + "?list=view%3Dall"
    first = TimeEntry.objects.get()
    assert first.person == first.actor == agent
    assert client.post(add, data).context["form"].non_field_errors()
    ticket.refresh_from_db()
    correct = reverse("work_time:correct", args=[ticket.pk, first.pk])
    client.force_login(make_user("colleague", "technical"))
    assert client.get(correct).status_code == 403
    assert client.post(correct, data).status_code == 403
    assert correct.encode() not in client.get(detail_url(ticket)).content
    client.force_login(admin)
    assert client.get(correct).context["form"].initial["minutes"] == 35
    data.update(expected_revision=ticket.revision, minutes=15, work_note="Shorter call")
    assert client.post(correct, data).context["form"].errors["reason"]
    assert client.post(correct, dict(data, reason="Checked the log")).status_code == 302
    ticket.refresh_from_db()
    assert client.get(correct).status_code == 404
    second = TimeEntry.objects.get(replaces=first)
    assert second.person == agent and second.actor == admin
    assert (
        client.post(add, dict(data, expected_revision=ticket.revision, minutes=7)).status_code
        == 302
    )
    page = client.get(detail_url(ticket))
    summary = page.context["time_worked"]
    assert summary["total"] == 22
    assert dict(summary["people"]) == {agent: 15, admin: 7}
    assert b"Earlier versions (1)" in page.content and b"Checked the log" in page.content
    client.force_login(agent)
    ticket.refresh_from_db()
    correct = reverse("work_time:correct", args=[ticket.pk, second.pk])
    data.update(expected_revision=ticket.revision, minutes=0, reason="Duplicate")
    assert client.post(correct, data).status_code == 302
    page = client.get(detail_url(ticket))
    assert page.context["time_worked"]["total"] == 7
    assert b"Earlier versions (2)" in page.content and b"0 min (cancelled)" in page.content


@pytest.mark.parametrize("kind", ["reply", "note", "contact"])
def test_composer_time_is_staff_only(client, clinic_portal, category, agent, kind):
    ticket = new_request(
        clinic_portal, category, channel="portal", first_entry_kind="reply", first_entry_body="Help"
    )
    client.force_login(agent)
    response = post_entry(
        client,
        ticket,
        kind=kind,
        body="Called the office",
        minutes=12,
        work_note="Private time note",
        contact_direction="to_client",
        contact_channel="phone",
        contact_outcome="spoke_with",
    )
    assert response.status_code == 302
    saved = TimeEntry.objects.get()
    assert saved.entry.kind == kind and saved.entry.body == "Called the office"
    assert saved.worked_on == services.today(ticket)
    assert saved.minutes == 12 and saved.work_note == "Private time note"
    ticket.refresh_from_db()
    assert ticket.revision == 2
    client.force_login(clinic_portal)
    page = client.get(reverse("portal:request-detail", args=[ticket.number]))
    assert page.status_code == 200 and b"Private time note" not in page.content
    assert b"Time worked" not in page.content and b"work_note" not in page.content
    assert (b"Called the office" in page.content) == (kind == "reply")
    assert client.get(reverse("work_time:add", args=[ticket.pk])).status_code == 403


@pytest.mark.parametrize(
    ("minutes", "day", "error"),
    [
        ("", "", "minutes"),
        ("1.5", "", "minutes"),
        ("0", "", "minutes"),
        ("1441", "", "minutes"),
        ("12", "2999-01-01", "worked_on"),
    ],
)
def test_invalid_time_keeps_composer_without_saving(client, ticket, agent, minutes, day, error):
    client.force_login(agent)
    page = post_entry(
        client, ticket, body="Unsent", minutes=minutes, worked_on=day, work_note="Draft note"
    )
    assert page.status_code == 400
    assert page.context["composer"].errors[error]
    assert b"Draft note" in page.content and b"Unsent" in page.content
    assert not ticket.entries.filter(body="Unsent").exists() and not ticket.time_entries.exists()


def test_policy_and_resolution(client, admin, agent, ticket):
    url = reverse("work_time:settings")
    client.force_login(agent)
    assert client.get(url).status_code == 403
    client.force_login(admin)
    form = client.get(url).context["form"]
    assert form.initial["mode"] == "off"
    data = dict(
        expected_revision=form.initial["expected_revision"], mode="selected", reason="Pilot"
    )
    assert client.post(url, data).context["form"].errors["categories"]
    data.update(categories=[ticket.category_id])
    assert client.post(url, data).url == reverse("desk:request-list")
    assert client.post(url, data).context["form"].non_field_errors()
    assert policy.required(ticket)
    client.force_login(agent)
    assert b"Time required" in client.get(detail_url(ticket)).content
    status = reverse("desk:request-status", args=[ticket.pk])
    resolution = dict(status="resolved", summary="Returned call", expected_revision=ticket.revision)
    assert client.post(status, resolution).context["form"].non_field_errors()
    assert post_entry(client, ticket, minutes=10).status_code == 302
    ticket.refresh_from_db()
    resolution.update(expected_revision=ticket.revision)
    assert client.post(status, resolution).status_code == 302
    ticket.refresh_from_db()
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        created_at=ticket.resolved_at - timedelta(minutes=127)
    )
    assert b"2 h 7 min" in client.get(detail_url(ticket)).content
    assert (
        client.post(status, dict(status="closed", expected_revision=ticket.revision)).status_code
        == 302
    )
    ticket.refresh_from_db()
    add = reverse("work_time:add", args=[ticket.pk])
    data = dict(minutes=3, worked_on=services.today(ticket), expected_revision=ticket.revision)
    assert client.post(add, data).status_code == 302
    assert client.get(detail_url(ticket)).context["time_worked"]["total"] == 13


@pytest.mark.parametrize("emergency", [False, True])
def test_read_only_ticket_has_no_time(client, admin, agent, ticket, quality, join, emergency):
    from desk import emergency as access
    from desk.models import EmergencyKind
    from desk.tests.test_emergency_restricted import grant
    from teams.models import TeamPolicy
    from ticket_tasks import services as tasks

    record = services.record(
        actor=admin,
        ticket=ticket,
        minutes=8,
        worked_on=services.today(ticket),
        expected_revision=ticket.revision,
        work_note="Private time record",
    )
    if emergency:
        ticket.category.is_restricted = True
        ticket.category.save()
        grant(agent, "use_emergency_access")
        access.start(
            actor=agent,
            ticket_id=ticket.pk,
            reason="other",
            explanation="Urgent client query",
            kind=EmergencyKind.RESTRICTED_TICKET,
        )
    else:
        join(agent, quality)
        TeamPolicy.objects.create(is_enabled=True)
        tasks.add(
            ticket=ticket,
            actor=admin,
            team=quality,
            assignee=agent,
            title="Check address",
            expected_revision=record.ticket.revision,
        )
    client.force_login(agent)
    page = client.get(detail_url(ticket))
    assert page.status_code == 200 and page.context["read_only"]
    assert page.context["time_worked"] is None
    assert b"Private time record" not in page.content
    assert b'id="time-worked"' not in page.content
    assert b"work_note" not in page.content
    for url in (
        reverse("work_time:add", args=[ticket.pk]),
        reverse("work_time:correct", args=[ticket.pk, record.pk]),
    ):
        assert url.encode() not in page.content
        assert client.get(url).status_code == client.post(url, {}).status_code == 404
