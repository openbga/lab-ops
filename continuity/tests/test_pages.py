"""Staff registers and forms, including direct requests and the notice lookup."""

from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from client_notices import services as notice_services
from client_notices.selectors import today as notice_today
from client_notices.tests.factories import post_notice
from clients.models import Client
from continuity import services
from continuity.models import Disruption, Exercise, Kind
from locations.models import PerformingLaboratory, Region
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db

DISRUPTION_ENTRY = {
    "title": "Dispatch phone outage",
    "kind": Kind.OUTAGE,
    "started_at": "2025-02-01T09:15",
    "affected": "Dispatch office calls",
    "actions": "Used the service desk extension.",
}
EXERCISE_ENTRY = {
    "occurred_on": "2025-01-05",
    "scenario": "Desk rota exercise",
    "lessons": "The printed contact list was out of date.",
}


def url(name, *args):
    return reverse(f"continuity:{name}", args=args)


def notice_lookup():
    return reverse("lookup", args=["continuity-notices"])


@pytest.fixture
def notice_audience(make_user):
    organization = Client.objects.create(name="North Orchard Office")
    make_user("continuity_portal", client=organization)
    return organization


@pytest.fixture
def notice(manager, notice_audience):
    return post_notice(
        manager,
        client=notice_audience,
        title="Dispatch hours",
        starts_on=notice_today() + timedelta(days=1),
    )


def test_disruption_full_page_form_and_stale_edit(client, continuity_enabled, manager, notice):
    client.force_login(manager)
    create = url("create")
    register = client.get(url("list"))
    assert register.context["page_title"] == "Service disruptions"
    assert f'href="{create}"' in register.text
    assert f'href="{url("exercises")}"' in register.text

    # Follow the ordinary link with a preselected notice and submit without dialog headers.
    page = client.get(create, {"notice": notice.pk})
    form = page.context["form"]
    assert page.context["page_title"] == "Log disruption"
    for name, label in {
        "title": "Title",
        "kind": "Service",
        "started_at": "Started at",
        "ended_at": "Ended at",
        "affected": "What was affected",
        "actions": "Actions taken",
        "notice": "Client notice (optional)",
    }.items():
        assert form[name].label == label
    assert form["notice"].value() == notice.pk
    widget = str(form["notice"])
    assert f'data-vr-lookup="{notice_lookup()}"' in widget
    assert "selected" in widget and f"{notice.number} · {notice.title}" in widget

    details = {**DISRUPTION_ENTRY, "notice": notice.pk}
    result = client.post(create, details)
    record = Disruption.objects.get()
    detail = url("detail", record.pk)
    edit = url("edit", record.pk)
    assert result.status_code == 302 and result.url == detail
    assert record.notice == notice
    page = client.get(detail)
    assert page.context["page_title"] == record.number
    assert f'href="{edit}"' in page.text
    assert "Ongoing" in page.text
    assert "no-store" in page["Cache-Control"]

    edit_page = client.get(edit)
    form = edit_page.context["form"]
    assert edit_page.context["page_title"] == "Edit disruption"
    assert form["expected_revision"].value() == 1
    assert form["notice"].value() == notice.pk
    assert form["reason"].label == "Reason for change"
    change = {**details, "expected_revision": 1, "ended_at": "2025-02-01T11:40"}
    invalid = client.post(edit, change)
    assert "reason" in invalid.context["form"].errors
    assert invalid.context["form"]["ended_at"].value() == change["ended_at"]
    change["reason"] = "Recorded the end of the outage."
    result = client.post(edit, change, headers={"X-VR-Form": "1"})
    assert result.status_code == 204 and result["HX-Redirect"] == detail
    page = client.get(detail)
    assert "Restored" in page.text and change["reason"] in page.text

    restored_change = {
        **change,
        "expected_revision": 2,
        "actions": "Used the dispatch desk extension.",
        "reason": "Corrected the desk name.",
    }
    assert client.post(edit, restored_change).url == detail
    stale = client.post(edit, {**restored_change, "actions": "Used the reception desk extension."})
    assert stale.context["form"].non_field_errors()
    assert stale.context["form"]["expected_revision"].value() == "2"
    assert "Used the reception desk extension." in stale.text
    record.refresh_from_db()
    assert record.revision == 3
    assert record.actions == restored_change["actions"]
    history = reverse("record_history:detail", args=["disruption", record.pk])
    assert f'href="{history}"' in client.get(detail).text
    page = client.get(history)
    assert page.status_code == 200
    assert restored_change["reason"] in page.text


def test_history_survives_a_start_time_outside_the_reader_zone_range(
    client, continuity_enabled, manager, settings
):
    settings.TIME_ZONE = "UTC"
    PerformingLaboratory.objects.create(code="WEST", name="West office")
    client.force_login(manager)
    client.post(reverse("account-time-zone"), {"timezone": "America/New_York"})
    # A mistyped year can be corrected, but the first revision still has to render.
    initial = {**DISRUPTION_ENTRY, "started_at": "0001-01-01T00:00"}
    assert client.post(url("create"), initial).status_code == 302
    record = Disruption.objects.get()
    correction = {**DISRUPTION_ENTRY, "expected_revision": 1, "reason": "Correct the start."}
    assert client.post(url("edit", record.pk), correction).status_code == 302

    history = reverse("record_history:detail", args=["disruption", record.pk])
    page = client.get(history, {"earlier": 1, "later": 2})
    assert page.status_code == 200
    original = "0001-01-01T00:00:00+00:00"
    assert page.text.count(f'<time dir="ltr" datetime="{original}">{original}</time>') == 3
    assert "2025-02-01 04:15:00.000000 EST" in page.text


def test_notice_lookup_and_form_accept_historical_postings(
    client, continuity_enabled, manager, notice, notice_audience
):
    old_post = timezone.now() - timedelta(days=3)
    old_start = notice_today(old_post) + timedelta(days=1)
    expired = post_notice(
        manager,
        client=notice_audience,
        title=notice.title,
        happened_at=old_post,
        starts_on=old_start,
        ends_on=old_start,
    )
    client.force_login(manager)
    create = url("create")
    notice_services.withdraw(manager, notice, reason="Updated dispatch hours.")
    matched = client.get(notice_lookup(), {"q": "Dispatch hours"})
    assert [row["value"] for row in matched.json()["results"]] == [str(notice.pk), str(expired.pk)]
    for posting in (notice, expired):
        response = client.get(notice_lookup(), {"q": f"dispatch {posting.number.lower()}"})
        assert response.status_code == 200
        assert response.json() == {
            "results": [{"value": str(posting.pk), "text": f"{posting.number} · {posting.title}"}],
            "more": False,
        }
    assert client.get(create, {"notice": "999999"}).status_code == 404
    invalid = client.post(create, {**DISRUPTION_ENTRY, "notice": "999999"})
    assert "notice" in invalid.context["form"].errors
    assert not Disruption.objects.exists()

    # The selected notice in the submitted form takes precedence over the link that opened it.
    result = client.post(f"{create}?notice={notice.pk}", {**DISRUPTION_ENTRY, "notice": expired.pk})
    record = Disruption.objects.get()
    assert result.url == url("detail", record.pk)
    assert record.notice == expired
    page = client.get(result.url)
    assert "Expired" in page.text
    assert reverse("client_notices:detail", args=[expired.pk]) in page.text
    edit = url("edit", record.pk)
    assert f"{expired.number} · {expired.title}" in str(client.get(edit).context["form"]["notice"])
    result = client.post(
        edit,
        {
            **DISRUPTION_ENTRY,
            "notice": notice.pk,
            "expected_revision": 1,
            "reason": "Linked the notice about this outage.",
        },
    )
    assert "Withdrawn" in client.get(result.url).text


def test_disruption_times_use_the_laboratory_zone(client, continuity_enabled, manager, settings):
    settings.TIME_ZONE = "America/New_York"
    client.force_login(manager)
    create = url("create")
    for values, field in (
        ({"started_at": "2025-03-09T02:30"}, "started_at"),
        ({"started_at": "2025-11-02T01:30"}, "started_at"),
        ({"started_at": "2025-02-01"}, "started_at"),
        ({"started_at": "2025-02-01T09:15+00:00"}, "started_at"),
        ({"ended_at": DISRUPTION_ENTRY["started_at"]}, "ended_at"),
        ({"ended_at": "2025-02-01T09:14"}, "ended_at"),
        ({"ended_at": "2025-03-09T02:30"}, "ended_at"),
        (
            {"started_at": (timezone.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")},
            "started_at",
        ),
        (
            {"ended_at": (timezone.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")},
            "ended_at",
        ),
    ):
        response = client.post(create, {**DISRUPTION_ENTRY, **values})
        assert field in response.context["form"].errors, values
        assert response.context["form"][field].value() == values[field]
        assert not Disruption.objects.exists()

    with timezone.override("America/Los_Angeles"):
        response = client.post(create, {**DISRUPTION_ENTRY, "ended_at": "2025-02-01T11:40"})
        record = Disruption.objects.get()
        assert record.started_at == datetime(2025, 2, 1, 14, 15, tzinfo=UTC)
        assert record.ended_at == datetime(2025, 2, 1, 16, 40, tzinfo=UTC)
        page = client.get(response.url)
        assert "09:15" in page.text and "11:40" in page.text
        edit_page = client.get(url("edit", record.pk))
        assert settings.TIME_ZONE in edit_page.text
        assert 'value="2025-02-01T09:15"' in edit_page.text

    precise_start = record.started_at.replace(second=23, microsecond=456789)
    precise = services.create(
        actor=manager,
        title="Reduced service desk hours",
        kind=Kind.LIMITED,
        started_at=precise_start,
        affected="Service desk calls",
        actions="Recorded the temporary hours.",
    )
    edit = url("edit", precise.pk)
    page = client.get(edit)
    assert 'value="2025-02-01T09:15:23"' in page.text
    assert 'step="any"' in str(page.context["form"]["started_at"])
    result = client.post(
        edit,
        {
            **DISRUPTION_ENTRY,
            "title": precise.title,
            "kind": precise.kind,
            "started_at": "2025-02-01T09:15:23",
            "expected_revision": 1,
            "reason": "Clarified what was affected.",
        },
    )
    assert result.url == url("detail", precise.pk)
    precise.refresh_from_db()
    assert precise.started_at == precise_start


def test_exercise_full_page_record_correction_and_stale_submission(
    client, continuity_enabled, manager, settings, monkeypatch
):
    settings.TIME_ZONE = "America/New_York"
    monkeypatch.setattr(timezone, "now", lambda: datetime(2025, 1, 6, 2, tzinfo=UTC))
    client.force_login(manager)
    register = client.get(url("exercises"))
    assert register.context["page_title"] == "Continuity exercises"
    assert f'href="{url("list")}"' in register.text
    create = url("exercise-create")
    assert f'href="{create}"' in register.text
    page = client.get(create)
    assert page.context["page_title"] == "Record exercise"
    form = page.context["form"]
    assert form["occurred_on"].label == "Exercise date"
    assert form["scenario"].label == "Scenario"
    assert form["lessons"].label == "Lessons learned"
    future = client.post(create, {**EXERCISE_ENTRY, "occurred_on": "2025-01-06"})
    assert "occurred_on" in future.context["form"].errors
    assert future.context["form"]["lessons"].value() == EXERCISE_ENTRY["lessons"]
    assert not Exercise.objects.exists()

    result = client.post(create, EXERCISE_ENTRY)
    record = Exercise.objects.get()
    detail = url("exercise", record.pk)
    assert result.status_code == 302 and result.url == detail
    page = client.get(detail)
    assert page.context["page_title"] == record.number
    assert EXERCISE_ENTRY["lessons"] in page.text
    edit = url("exercise-edit", record.pk)
    assert f'href="{edit}"' in page.text
    page = client.get(edit)
    assert page.context["page_title"] == "Correct exercise"
    assert page.context["form"]["expected_revision"].value() == 1
    change = {
        **EXERCISE_ENTRY,
        "expected_revision": 1,
        "lessons": "Replace the printed contact list.",
    }
    assert "reason" in client.post(edit, change).context["form"].errors
    change["reason"] = "Clarified the lesson."
    assert client.post(edit, change).url == detail
    stale = client.post(edit, {**change, "lessons": "Check the handoff sheet."})
    assert stale.context["form"].non_field_errors()
    assert stale.context["form"]["expected_revision"].value() == "1"
    assert "Check the handoff sheet." in stale.text
    record.refresh_from_db()
    assert record.lessons == change["lessons"]
    assert record.revision == 2
    history = reverse("record_history:detail", args=["continuity-exercise", record.pk])
    assert f'href="{history}"' in client.get(detail).text
    assert change["reason"] in client.get(history).text


def test_disruption_filters_sort_and_pagination(client, manager, disruption, notice):
    client.force_login(manager)
    restored = services.create(
        actor=manager,
        title="Reduced service desk hours",
        kind=Kind.LIMITED,
        started_at=disruption.started_at - timedelta(hours=2),
        ended_at=disruption.started_at - timedelta(hours=1),
        affected="Service desk calls",
        actions="Recorded the temporary hours.",
        notice=notice,
    )
    register = url("list")

    def rows(**filters):
        return list(client.get(register, filters).context["page_obj"])

    assert rows() == [disruption, restored]
    assert rows(q=restored.number.lower()) == [restored]
    assert rows(q="phone outage") == [disruption]
    assert rows(state="ongoing") == [disruption]
    assert rows(state="restored") == [restored]
    assert rows(kind=Kind.LIMITED) == [restored]
    assert rows(notice=notice.pk) == [restored]
    assert rows(q="No matching title") == []
    invalid = client.get(register, {"state": "other"})
    assert not invalid.context["page_obj"]
    assert "These filters cannot be applied" in invalid.text

    earlier = [
        services.create(
            actor=manager,
            title=f"Dispatch desk outage {number:02d}",
            kind=Kind.OUTAGE,
            started_at=restored.started_at - timedelta(days=number),
            affected="Dispatch office calls",
            actions="Recorded the change.",
        )
        for number in range(1, 25)
    ]
    assert rows() == [disruption, restored, *earlier[:-1]]
    assert rows(page=2) == earlier[-1:]
    assert rows(per_page=50) == [disruption, restored, *earlier]
    assert rows(sort="started_at") == [*reversed(earlier), restored, disruption]


def test_exercise_filters_and_sorts(client, manager, exercise):
    earlier = services.record_exercise(
        actor=manager,
        occurred_on=exercise.occurred_on - timedelta(days=1),
        scenario="Service desk exercise",
        lessons="Review the reception contact list.",
    )
    client.force_login(manager)
    register = url("exercises")

    def rows(**filters):
        return list(client.get(register, filters).context["page_obj"])

    assert rows() == [exercise, earlier]
    assert rows(q=earlier.number.lower()) == [earlier]
    assert rows(q="Service desk") == [earlier]
    assert rows(sort="occurred_on") == [earlier, exercise]
    assert rows(q="No matching scenario") == []


def _record_paths(disruption, exercise):
    reads = (
        url("list"),
        url("detail", disruption.pk),
        url("exercises"),
        url("exercise", exercise.pk),
        notice_lookup(),
    )
    writes = {
        url("create"): DISRUPTION_ENTRY,
        url("edit", disruption.pk): {
            **DISRUPTION_ENTRY,
            "expected_revision": 1,
            "reason": "Corrected the record.",
        },
        url("exercise-create"): EXERCISE_ENTRY,
        url("exercise-edit", exercise.pk): {
            **EXERCISE_ENTRY,
            "expected_revision": 1,
            "reason": "Clarified the lesson.",
        },
    }
    history = (
        reverse("record_history:detail", args=["disruption", disruption.pk]),
        reverse("record_history:detail", args=["continuity-exercise", exercise.pk]),
    )
    return reads, writes, history


def test_pages_and_lookup_need_an_active_human_manager_with_all_regions(
    client, manager, disruption, exercise, notice, notice_audience, make_user
):
    technician = make_user("continuity_technician", "technical")
    auditor = make_user("continuity_auditor")
    auditor.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_audit_records")
    )
    owner = make_user("continuity_owner", is_staff=True, is_superuser=True)
    portal = make_user("continuity_second_portal", client=notice_audience)
    admin = make_user("continuity_admin", "admin")
    regional = make_user("continuity_regional_supervisor", "supervisor")
    inactive = make_user("continuity_inactive", "supervisor", is_active=False)
    machine = make_user("continuity_machine", "supervisor", is_machine=True, is_active=False)
    region = Region.objects.create(name="North")
    RegionGrant.objects.create(user=regional, region=region, granted_by=admin)
    for actor in (admin, manager, technician, auditor, owner):
        RegionGrant.objects.create(user=actor, granted_by=admin)
    RegionPolicy.objects.create(is_enabled=True)

    reads, writes, history = _record_paths(disruption, exercise)
    for actor in (technician, auditor, owner, portal, regional):
        client.force_login(actor)
        for path in (*reads, *writes):
            assert client.get(path).status_code == 403, (actor, path)
        for path, values in writes.items():
            assert client.post(path, values).status_code == 403, (actor, path)
        for path in history:
            assert client.get(path).status_code in (403, 404), (actor, path)

    client.logout()
    for actor in (None, inactive, machine):
        if actor:
            client.force_login(actor)
        for path in (*reads, *writes, *history):
            assert client.get(path).status_code == 302, (actor, path)

    for actor in (admin, manager):
        client.force_login(actor)
        for path in (*reads, *writes, *history):
            assert client.get(path).status_code == 200, (actor, path)
    assert list(Disruption.objects.values_list("pk", "revision")) == [(disruption.pk, 1)]
    assert list(Exercise.objects.values_list("pk", "revision")) == [(exercise.pk, 1)]


def test_switch_hides_both_registers_lookup_and_history(
    client, continuity_enabled, manager, disruption, exercise
):
    client.force_login(manager)
    reads, writes, history = _record_paths(disruption, exercise)
    continuity_enabled.is_enabled = False
    continuity_enabled.save(update_fields=["is_enabled"])
    for path in (*reads, *writes, *history):
        assert client.get(path).status_code == 404, path
    for path, values in writes.items():
        assert client.post(path, values).status_code == 404, path

    continuity_enabled.is_enabled = True
    continuity_enabled.save(update_fields=["is_enabled"])
    assert disruption.title in client.get(url("detail", disruption.pk)).text
    assert exercise.scenario in client.get(url("exercise", exercise.pk)).text
