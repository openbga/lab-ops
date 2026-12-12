"""Duplicate links and their history follow current access to both tickets."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from attachments.inspection import inspect_bytes
from attachments.services import create_request_with_files
from attachments.tests.conftest import PDF
from clients.models import PortalAccess
from desk import emergency, services
from desk.models import EmergencyKind, EntryKind, Status
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy

from .test_portal import main, raise_staff, set_status

pytestmark = pytest.mark.django_db

REASON = "Second call confirmed by dispatch."


def mark(actor, source, target):
    services.mark_duplicate(
        actor=actor,
        request=source,
        expected_revision=source.revision,
        continuing=target,
        continuing_revision=target.revision,
        reason=REASON,
    )
    target.refresh_from_db()


def staff(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def portal(ticket):
    return reverse("portal:request-detail", args=[ticket.number])


def test_links_open_the_original_conversation_and_files(
    client, agent, clinic, clinic_portal, category
):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    source = create_request_with_files(
        actor=agent,
        client=clinic,
        category=category,
        subject="Office hours",
        first_entry_kind=EntryKind.REPLY,
        first_entry_body="Our office hours are attached.",
        channel="phone",
        files=[inspect_bytes("schedule.pdf", PDF)],
    )
    services.add_entry(
        actor=agent,
        request=source,
        expected_revision=source.revision,
        kind=EntryKind.NOTE,
        body="Private dispatch note",
    )
    source.refresh_from_db()
    target = raise_staff(agent, category, clinic)
    client.force_login(agent)
    action = reverse("desk:request-duplicate", args=[source.pk])
    assert f'href="{action}?list=q%3Doffice"' in main(
        client.get(staff(source), {"list": "q=office"})
    )
    assert "Mark as duplicate" not in main(client.get(staff(raise_staff(agent, category))))
    mark(agent, source, target)
    for reader, url in [(agent, staff), (clinic_portal, portal)]:
        client.force_login(reader)
        current = main(client.get(url(target)))
        assert f'href="{url(source)}">{source.number}</a>' in current
        assert "schedule.pdf" not in current
        assert "Our office hours" not in current
        closed = main(client.get(url(source)))
        assert "Closed as a duplicate" in closed
        assert f'href="{url(target)}">{target.number}</a>' in closed
        assert "schedule.pdf" in closed and "Our office hours" in closed
        assert ("Private dispatch note" in closed) == (reader == agent)
        assert "Mark as duplicate" not in closed
        assert REASON not in current + closed

    set_status(target, Status.CLOSED)
    assert "Work continued on" in main(client.get(portal(source)))


@pytest.mark.parametrize("hide_source", [True, False])
def test_portal_loses_site_access(
    client, agent, clinic, clinic_site, clinic_portal, category, hide_source
):
    access = PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    visible = raise_staff(agent, category, clinic, clinic_site)
    hidden = raise_staff(agent, category, clinic, subject="Other office")
    source, target = (hidden, visible) if hide_source else (visible, hidden)
    mark(agent, source, target)
    client.force_login(clinic_portal)
    assert hidden.number in main(client.get(portal(visible)))
    access.whole_organization = False
    access.save()
    access.sites.add(clinic_site)
    page = main(client.get(portal(visible)))
    assert hidden.number not in page and hidden.subject not in page
    assert "Duplicates" not in page
    assert ("Closed as a duplicate" in page) == (not hide_source)
    assert client.get(portal(hidden)).status_code == 404


@pytest.mark.parametrize("hide_source", [True, False])
def test_supervisor_loses_region_access(client, make_user, clinic, category, hide_source):
    supervisor = make_user("lead", "supervisor")
    north = Region.objects.create(name="North")
    RegionCountry.objects.create(region=north, country="CA")
    visible = raise_staff(supervisor, category, clinic, country="CA")
    hidden = raise_staff(supervisor, category, clinic, country="AR", subject="Distant office")
    source, target = (hidden, visible) if hide_source else (visible, hidden)
    mark(supervisor, source, target)
    client.force_login(supervisor)
    history = reverse("desk:request-history", args=[visible.pk])
    assert REASON in main(client.get(history))
    assert hidden.number in main(client.get(staff(visible)))
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(granted_by=supervisor, user=supervisor, region=north)
    response = client.get(staff(visible))
    page = main(response)
    assert hidden.number not in page and hidden.subject not in page
    assert "Duplicates" not in page
    assert ("Closed as a duplicate" in page) == (not hide_source)
    if hide_source:
        assert "Mark as duplicate" in page  # Its absence would reveal the hidden source.
    assert all(entry.event_action != "duplicate_linked" for entry in response.context["entries"])
    assert REASON not in main(client.get(history))


def test_emergency_access_does_not_extend_links(
    client, make_user, agent, clinic, category, privacy_category
):
    lead = make_user("lead", "supervisor")
    target = raise_staff(lead, category, clinic)
    ordinary = raise_staff(lead, category, clinic)
    restricted = raise_staff(lead, privacy_category, clinic)
    mark(lead, ordinary, target)
    mark(lead, restricted, target)
    agent.user_permissions.add(
        Permission.objects.get(codename="use_emergency_access", content_type__app_label="accounts")
    )
    emergency.start(
        actor=agent,
        ticket_id=restricted.pk,
        reason="other",
        explanation="The office needs an urgent update.",
        kind=EmergencyKind.RESTRICTED_TICKET,
    )
    client.force_login(agent)
    response = client.get(staff(target))
    page = main(response)
    assert ordinary.number in page and restricted.number not in page
    assert (
        sum(entry.event_action == "duplicate_linked" for entry in response.context["entries"]) == 1
    )
    closed = main(client.get(staff(restricted)))
    assert "Closed as a duplicate" in closed
    assert target.number not in closed
