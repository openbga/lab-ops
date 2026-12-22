"""The display zone is a reader preference. No calendar or input field uses it."""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from django.template import Context, Template
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core import preferences
from core.models import Announcement, AuditEvent, UserPreference
from desk.story import happened_at
from locations.models import Region
from locations.timezones import automatic_zone, display_time, reader_zone
from teams.models import TeamMembership
from tests.test_announcements import form_data
from tests.test_dashboard_rows import make_tickets

pytestmark = pytest.mark.django_db


def test_single_lab_keeps_existing_display_and_has_no_setting(client, staff, settings):
    settings.TIME_ZONE = "UTC"
    user = staff("reader", "technical")
    Region.objects.create(name="Coast")
    with happened_at(datetime(2026, 12, 28, 4, 46, tzinfo=UTC)):
        client.force_login(user)
        dashboard = client.get(reverse("dashboard"))
    assert dashboard.context["reader_zone"] == ""
    assert ">04:46</time>" in dashboard.text
    url = reverse("account-time-zone")
    assert url not in dashboard.text
    assert client.get(url).status_code == 404
    assert client.post(url, {"timezone": "Asia/Tokyo"}).status_code == 404


def test_automatic_follows_only_active_teams_sharing_a_zone(regional_network, staff, settings):
    settings.TIME_ZONE = "UTC"
    reader = staff("reader", "technical")
    network = regional_network
    assert automatic_zone(reader) == "UTC"
    TeamMembership.objects.create(user=reader, team=network.teams["NORTH"])
    assert automatic_zone(reader) == "America/Toronto"
    other = network.teams["SOUTH"]
    TeamMembership.objects.create(user=reader, team=other)
    assert automatic_zone(reader) == "UTC"
    other.is_active = False
    other.save(update_fields=["is_active"])
    assert automatic_zone(reader) == "America/Toronto"


def test_choice_is_for_this_staff_account_and_survives_new_sessions(
    regional_network, client, staff, settings
):
    settings.TIME_ZONE = "UTC"
    reader = staff("reader", "technical")
    TeamMembership.objects.create(user=reader, team=regional_network.teams["NORTH"])
    client.force_login(reader)
    url = reverse("account-time-zone")
    assert "Automatic (America/Toronto)" in client.get(url).text
    for posted in ({}, {"timezone": "America/Unknown"}):
        page = client.post(url, posted)
        assert "timezone" in page.context["form"].errors
    assert (
        client.post(url, {"timezone": "Asia/Tokyo", "user": regional_network.admin.pk}).status_code
        == 302
    )
    event = AuditEvent.objects.get(action="account.display_timezone_changed")
    assert event.actor == reader
    assert event.before == {"timezone": None} and event.after == {"timezone": "Asia/Tokyo"}
    client.force_login(regional_network.admin)
    assert client.get(reverse("dashboard")).context["reader_zone"] == "UTC"
    client.force_login(reader)
    assert client.get(reverse("dashboard")).context["reader_zone"] == "Asia/Tokyo"
    client.post(url, {"timezone": "auto"})
    assert client.get(reverse("dashboard")).context["reader_zone"] == "America/Toronto"
    assert not UserPreference.objects.filter(key=preferences.TIME_ZONE_KEY).exists()


def test_portal_and_no_role_have_no_choice(
    client, regional_network, client_org, portal_user, settings
):
    settings.TIME_ZONE = "UTC"
    url = reverse("account-time-zone")
    for user in (portal_user(client_org), User.objects.create_user("no-role")):
        client.force_login(user)
        assert client.get(url).status_code == 403
        assert client.post(url, {"timezone": "Asia/Tokyo"}).status_code == 403
        page = client.get(reverse("account-sessions"))
        assert url not in page.text and page.context["reader_zone"] == "UTC"
        assert (
            client.post(
                reverse("preference"),
                {"key": preferences.TIME_ZONE_KEY, "value": "Asia/Tokyo"},
                content_type="application/json",
            ).status_code
            == 400
        )


def test_bad_saved_value_and_failed_audit_leave_the_default(regional_network, client):
    user = regional_network.admin
    row = UserPreference.objects.create(user=user, key=preferences.TIME_ZONE_KEY, value="Unknown")
    client.force_login(user)
    url = reverse("account-time-zone")
    assert client.get(url).context["form"]["timezone"].value() == "auto"
    with patch("accounts.time_zone.record_event", side_effect=RuntimeError("No audit")):
        with pytest.raises(RuntimeError, match="No audit"):
            client.post(url, {"timezone": "Asia/Tokyo"})
    row.refresh_from_db()
    assert row.value == "Unknown"


def test_single_lab_history_distinguishes_both_passes_of_a_repeated_hour():
    template = Template(
        "{% load ui %}{% for instant in instants %}"
        "{% history_item title='Saved' at=instant %}"
        '{% include "core/record_history_value.html" with value=instant only %}'
        "{% endfor %}"
    )
    instants = [datetime(2026, 11, 1, h, 30, tzinfo=UTC) for h in (5, 6)]
    with timezone.override("America/New_York"):
        text = template.render(Context({"instants": instants}))
    for zone, offset in (("EDT", "-04:00"), ("EST", "-05:00")):
        assert f">2026-11-01 01:30 {zone} (UTC{offset})</time>" in text
        assert f">2026-11-01 01:30:00.000000 {zone} (UTC{offset})</time>" in text
        assert f'datetime="2026-11-01T01:30:00{offset}"' in text


def test_dst_and_request_isolation_in_components(
    regional_network, staff, settings, rf, django_assert_num_queries
):
    settings.TIME_ZONE = "UTC"
    req = rf.get("/")
    req.user = staff("reader", "technical")
    TeamMembership.objects.create(user=req.user, team=regional_network.teams["NORTH"])
    assert reader_zone(req) == "America/Toronto"
    t = Template(
        "{% load ui %}{% for request in instants %}"
        "{% history_item title='Saved' at=request %}{% endfor %}"
    )
    context = Context({"instants": [datetime(2026, 11, 1, h, 30, tzinfo=UTC) for h in (5, 6)]})
    context.request = req
    with django_assert_num_queries(0), timezone.override("Asia/Tokyo"):
        text = t.render(context)
        assert timezone.get_current_timezone_name() == "Asia/Tokyo"
    assert "2026-11-01 01:30 EDT (UTC-04:00)" in text
    assert "2026-11-01 01:30 EST (UTC-05:00)" in text
    assert 'datetime="2026-11-01T01:30:00-05:00"' in text


def test_reader_midnight_in_ticket_groups_and_dashboard(regional_network, settings, client):
    from desk.models import ServiceRequest

    settings.TIME_ZONE = "UTC"
    reader = regional_network.admin
    with happened_at(datetime(2026, 12, 28, 4, 46, tzinfo=UTC)):
        client.force_login(reader)
        client.post(reverse("account-time-zone"), {"timezone": "America/Toronto"})
        make_tickets(reader, 1)
        page = client.get(reverse("dashboard"))
        assert "Sun 2026-12-27" in page.text and "Week 52" in page.text
        assert "23:46 EST" in page.text
        ticket = ServiceRequest.objects.get()
        detail = client.get(reverse("desk:request-detail", args=[ticket.pk]))
        assert '<time datetime="2026-12-27">2026-12-27</time>' in detail.text
        assert ">23:46 EST</time>" in detail.text


def test_announcements_use_organization_input_and_display_zone_only_for_output(
    client, regional_network, settings
):
    settings.TIME_ZONE = "UTC"
    client.force_login(regional_network.admin)
    client.post(reverse("account-time-zone"), {"timezone": "America/Toronto"})
    # Toronto skips this wall time. It is a valid time in the organization.
    data = form_data(starts_at="2026-03-08T02:30")
    assert client.post(reverse("announcement-create"), data).status_code == 302
    assert Announcement.objects.get().starts_at == datetime(2026, 3, 8, 2, 30, tzinfo=UTC)
    page = client.get(reverse("announcement-list"))
    assert "2026-03-07 21:30 EST" in page.text
    assert timezone.get_current_timezone_name() == "UTC"


def test_time_beyond_the_local_calendar_keeps_its_offset_and_precision():
    moment = datetime.max.replace(tzinfo=UTC)
    original = moment.isoformat()
    with timezone.override("Asia/Tokyo"):
        assert display_time(moment, "", "c") == original
        assert display_time(moment, "", "Y-m-d H:i:s.u T") == original
    signed = original.replace("+00:00", "Z")
    assert display_time(signed, "Asia/Tokyo", "signed") == signed


def test_signed_audit_time_is_displayed_without_changing_the_facts():
    from django.template.loader import render_to_string

    when = "2026-11-01T05:30:00+00:00"
    facts = {
        "audit": {"started_at": when},
        "report": {"signed_at": when, "signed_by": {"name": "A. Example"}},
    }
    template = "internal_audits/includes/report_facts.html"
    original = render_to_string(template, {"facts": facts})
    assert original.count(when) == 2
    local = render_to_string(template, {"facts": facts, "reader_zone": "America/Toronto"})
    assert local.count("2026-11-01 01:30:00-04:00 EDT") == 2
    assert facts["report"]["signed_at"] == when
