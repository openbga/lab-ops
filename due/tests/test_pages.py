"""Due and reminder settings through their normal HTTP entry points."""

# ruff: noqa: F811 - shared fixtures
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from approvals.tests.test_runtime import step, waiting
from core.models import AuditEvent, Lab, LabCertificate
from due import sources
from due.models import ReminderPolicy
from region_access.models import RegionGrant, RegionPolicy
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    agent,
    catalog,
    clinic,
    group,
    logistics,
    make_user,
    pickup,
    pickup_category,
    plain_static_storage,
    portal_user,
)
from request_forms.tests.test_values import staff_raise
from teams.models import Team, TeamMembership
from ticket_tasks.tests.test_services import add

pytestmark = pytest.mark.django_db


def test_due_links_and_filters_use_native_dates(client, admin, agent, pickup, monkeypatch):
    step(pickup, 1, agent, target_hours=2)
    ticket = staff_raise(admin, pickup, {"count": 1})
    ask = waiting(ticket)
    TeamMembership.objects.create(user=agent, team=ticket.team)
    cutoff = timezone.localdate(ask.due_at)
    task = add(ticket, admin, ticket.team, assignee=agent, due_date=cutoff - timedelta(days=1))
    scope_for = sources.scope_for
    monkeypatch.setattr(
        sources, "scope_for", lambda user, **kw: scope_for(user, now=ask.due_at, **kw)
    )

    client.force_login(agent)
    url = reverse("due:work")
    response = client.get(url)
    assert response.status_code == 200
    assert response.context["total"] == 2
    ticket_url = reverse("desk:request-detail", args=[ticket.pk])
    rows = response.context["items"]
    assert [row["url"] for row in rows] == [
        f"{ticket_url}#task-{task.pk}",
        f"{ticket_url}#approvals-heading",
    ]
    assert response.context["overdue_url"] == f"{url}?overdue=1"
    assert 'aria-describedby="due-kind-1"' in response.text
    assert rows[0]["late"]
    assert rows[1]["moment"] == ask.due_at and not rows[1]["late"]
    assert b"Confirm mailing address" not in response.content
    assert b"Review the shipping request" not in response.content

    overdue = client.get(url, {"overdue": "1"})
    assert not overdue.context["overdue_url"]
    assert overdue.context["total"] == 1
    assert overdue.context["items"][0]["identity"] == str(task.pk)
    approval = client.get(url, {"kind": "approval", "overdue": "1"})
    filtered = client.get(url, {"kind": "approval", "sort": "-date", "page": "2"})
    shortcut = filtered.context["overdue_url"]
    assert "page=" not in shortcut and "sort=-date" in shortcut
    assert "kind=approval" in shortcut and "overdue=1" in shortcut
    assert approval.context["total"] == 0
    assert b"No matching work" in approval.content

    for params in ({"kind": "unavailable"}, {"overdue": "yes"}):
        refused = client.get(url, params)
        assert refused.context["total"] == 0
        assert b"These filters cannot be applied" in refused.content


def test_team_and_oversight_scope_is_checked_on_every_read(
    client, admin, agent, logistics, pickup, portal_user
):
    ticket = staff_raise(admin, pickup, {"count": 1})
    task = add(ticket, admin, logistics, due_date=timezone.localdate() - timedelta(days=2))
    unrelated = Team.objects.create(name="Other team", slug="other")
    member = TeamMembership.objects.create(user=agent, team=logistics)
    url = reverse("due:work")

    assert client.get(url).status_code == 302
    client.force_login(portal_user)
    assert client.get(url).status_code == 403
    client.force_login(agent)
    assert client.get(url, {"team": logistics.pk}).status_code == 403
    assert client.get(url, {"scope": "oversight"}).status_code == 403
    member.is_lead = True
    member.save(update_fields=["is_lead"])

    scoped = client.get(url, {"team": logistics.pk, "kind": "ticket-task"})
    assert scoped.status_code == 200
    assert scoped.context["clear_url"] == f"{url}?team={logistics.pk}"
    assert scoped.context["items"][0]["identity"] == str(task.pk)
    assert f'name="team" value="{logistics.pk}"'.encode() in scoped.content
    assert not client.get(url).context["items"]
    assert client.get(url, {"team": unrelated.pk}).status_code == 403
    for params in ({"team": "-1"}, {"scope": "all"}, {"team": logistics.pk, "scope": "oversight"}):
        assert client.get(url, params).status_code == 400
    member.delete()
    assert client.get(url, {"team": logistics.pk}).status_code == 403

    client.force_login(admin)
    assert client.get(url, {"scope": "oversight", "kind": "ticket-task"}).context["total"] == 1
    RegionPolicy.objects.create(is_enabled=True)
    assert client.get(url, {"scope": "oversight", "kind": "ticket-task"}).context["total"] == 0


def test_due_pages_are_stable_across_equal_dates_and_keep_the_count(client, admin):
    Lab.objects.create(name="Example Lab")
    until = timezone.localdate() + timedelta(days=10)
    LabCertificate.objects.bulk_create(
        LabCertificate(authority="Example registry", number=f"SYN-{i}", valid_until=until)
        for i in range(26)
    )
    # References that look like markup or prose are replaced with the record ID.
    private = LabCertificate.objects.create(
        authority="Example registry", number="<b>Synthetic prose</b>", valid_until=until
    )
    client.force_login(admin)
    url = reverse("due:work")
    first = client.get(url, {"kind": "certificate-end"})
    second = client.get(url, {"kind": "certificate-end", "page": "2"})

    assert first.context["total"] == second.context["total"] == 27
    first_items = first.context["items"]
    second_items = second.context["items"]
    assert len(first_items) == 25 and len(second_items) == 2
    assert len({row["identity"] for row in first_items + second_items}) == 27
    assert b'data-vr-grid="due.work"' in first.content
    assert b"Synthetic prose" not in first.content + second.content
    [safe] = [row for row in first_items + second_items if row["identity"] == str(private.pk)]
    assert safe["number"] == str(private.pk)
    assert safe["date_label"] == "Valid until"


def test_reminders_authorizes_get_and_post_and_rejects_stale_form(client, admin, agent):
    url = reverse("due:reminders")
    work = reverse("due:work")
    settings = {"ahead_days": "4", "repeat_days": "2", "reason": "Weekly follow-up"}
    client.force_login(agent)
    assert client.get(url).status_code == 403
    assert client.post(url, settings).status_code == 403

    client.force_login(admin)
    region_policy = RegionPolicy.objects.create(is_enabled=True)
    assert client.get(url).status_code == 403
    assert client.post(url, settings).status_code == 403
    assert not client.get(work).context["show_settings"]
    grant = RegionGrant.objects.create(user=admin, granted_by=admin)
    assert client.get(work).context["show_settings"]

    initial = client.get(url)
    assert b"Reminders are off" in initial.content
    revision = initial.context["form"].initial["expected_revision"]
    invalid = client.post(url, {**settings, "expected_revision": revision, "repeat_days": ""})
    assert "repeat_days" in invalid.context["form"].errors
    assert not ReminderPolicy.objects.exists()

    assert client.post(url, {**settings, "expected_revision": revision}).url == work
    saved = ReminderPolicy.objects.get()
    assert saved.enabled and saved.revision > revision
    assert AuditEvent.objects.get(action="due.policy_changed").reason == settings["reason"]

    stale = client.post(url, {**settings, "ahead_days": "7", "expected_revision": revision})
    assert b"The reminder settings changed" in stale.content
    assert stale.context["form"]["ahead_days"].value() == "7"
    assert ReminderPolicy.objects.get().ahead_days == 4
    assert AuditEvent.objects.filter(action="due.policy_changed").count() == 1

    disabled = client.post(
        url,
        {
            "ahead_days": "",
            "repeat_days": "",
            "reason": "Pause reminders",
            "expected_revision": saved.revision,
        },
    )
    assert disabled.url == work
    assert not ReminderPolicy.objects.get().enabled
    assert AuditEvent.objects.filter(action="due.policy_changed").count() == 2

    grant.delete()
    assert client.get(url).status_code == 403
    region_policy.delete()
