"""Team scope, exact list links and fixed query costs for Desk oversight."""

from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from approvals.tests.test_runtime import step, waiting
from core import dashboards, desk_oversight
from core.dashboard_settings import save_settings
from desk import lists, services
from desk.models import ComplaintDecision, ContactDirection
from desk.story import happened_at
from request_forms.models import RequestTemplate
from request_forms.tests.test_values import staff_raise
from service_levels.models import RequestClock
from teams.models import Team
from ticket_tasks import services as tasks

from .test_contract import new_request, seen
from .test_my_work_filters import contact

pytestmark = pytest.mark.django_db
PARAMS = {"dashboard": "desk-oversight"}


def linked(user, url, now):
    query = QueryDict(urlsplit(url).query)
    assert lists.RequestFilter(query, user=user).is_valid()
    return set(lists.view_queryset(user, query, now=now).values_list("pk", flat=True))


def test_lead_sees_only_their_teams_and_loses_the_tab_and_filters_when_demoted(
    client, agent, make_user, category, accessioning, quality, join
):
    lead = join(agent, accessioning, lead=True)
    join(agent, quality)
    outsider = make_user("other-worker", "technical")
    join(outsider, quality, lead=True)
    ours = new_request(agent, category, team=accessioning)
    new_request(agent, category, team=quality)
    client.force_login(agent)
    url = reverse("dashboard")
    assert client.get(url).context["board"].key == "my-work"
    page = client.get(url, PARAMS | {"team": quality.pk})
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert "Team unavailable" in page.text and outsider.username not in page.text
    assert [r.row.key for r in page.context["queues"]] == ["complaints-over-age"]
    data = page.context["details"]
    assert data["members"] is None
    [row] = data["work"]["rows"]
    assert row["label"] == accessioning.name
    target = row["cells"][0]["url"]
    assert {t.pk for t in client.get(target).context["page_obj"]} == {ours.pk}
    [deadlines] = data["overdue_work"]["rows"]
    assert deadlines["label"] == accessioning.name
    decision_url, task_url = [cell["url"] for cell in deadlines["cells"]]
    assert [cell["count"] for cell in deadlines["cells"]] == [0, 0]
    assert client.get(decision_url).context["page_obj"].paginator.count == 0
    assert client.get(task_url).context["page_obj"].paginator.count == 0
    lead.is_lead = False
    lead.save()
    assert client.get(url, PARAMS).status_code == 404
    assert not client.get(target).context["page_obj"]
    assert client.get(decision_url).status_code == 404


def test_team_age_and_member_links_match_the_filters_at_laboratory_day_boundaries(
    agent, make_user, category, privacy_category, accessioning, quality, join, settings
):
    settings.TIME_ZONE = "America/New_York"
    now = datetime(2026, 11, 4, 3, 55, tzinfo=UTC)
    today = timezone.localdate(now)
    member = make_user("colleague", "technical")
    join(agent, accessioning, lead=True)
    join(member, accessioning)
    join(agent, quality)
    new_request(agent, category, team=quality)
    tickets = []
    for age in (0, 1, 2, 7, 8, 30, 31, 49):
        with happened_at(lists.laboratory_day_start(today - timedelta(days=age))):
            ticket = new_request(
                agent,
                category if age else privacy_category,
                team=accessioning,
                assignee=None if age == 1 else agent,
            )
            tickets.append(ticket)
    contact(agent, tickets[0], ContactDirection.FROM_CLIENT)
    for ticket, minutes in zip(tickets[:2], (-1, 1), strict=True):
        RequestClock.objects.update_or_create(
            request=ticket,
            defaults={
                "first_response_minutes": 60,
                "first_response_due_at": now + timedelta(minutes=minutes),
            },
        )
    with timezone.override("Asia/Tokyo"):
        reading = dashboards.read(agent, {}, now=now)
        data = desk_oversight.details(reading, {})
        assert data["selected"] == accessioning
        for key in ("work", "ages", "members"):
            for row in data[key]["rows"]:
                for cell in row["cells"]:
                    assert len(linked(agent, cell["url"], now)) == cell["count"]
        [work] = data["work"]["rows"]
        assert [cell["count"] for cell in work["cells"]] == [8, 1, 1, 1, 1]
        [ages] = data["ages"]["rows"]
        for index, cell in enumerate(ages["cells"]):
            assert linked(agent, cell["url"], now) == {
                ticket.pk for ticket in tickets[index * 2 : index * 2 + 2]
            }
        members = data["members"]["rows"]
        assert {row["label"]: [c["count"] for c in row["cells"]] for row in members} == {
            agent.username: [7, 1],
            member.username: [0, 0],
        }


def test_complaint_cutoff_and_restrictions_even_for_supervisor(
    client, make_user, agent, category, privacy_category, accessioning, quality, join
):
    supervisor = make_user("supervisor", "supervisor")
    admin = make_user("admin", "admin")
    join(agent, accessioning, lead=True)
    join(agent, quality)
    today = timezone.localdate()
    now = lists.laboratory_day_start(today) + timedelta(hours=6)
    for kind in (category, privacy_category):
        kind.is_complaint = True
        kind.save()
    cutoff = lists.laboratory_day_start(today - timedelta(days=5))
    with happened_at(cutoff):
        boundary = new_request(agent, category, team=accessioning)
    with happened_at(cutoff - timedelta(microseconds=1)):
        late = new_request(agent, category, team=accessioning)
        other = new_request(agent, category, team=quality)
        new_request(agent, privacy_category, team=accessioning)
        decided = new_request(agent, category, team=accessioning, assignee=agent)
        hidden = new_request(agent, privacy_category, team=accessioning, assignee=agent)
    for ticket in (decided, hidden):
        services.decide_complaint(
            actor=agent,
            request=ticket,
            expected_revision=seen(ticket),
            decision=ComplaintDecision.INVESTIGATE,
            rationale="Repeated delay.",
        )

    def rows(user):
        reading = dashboards.read(user, {}, now=now)
        return {
            row.row.key: row for row in dashboards.draw(desk_oversight.board(), reading)[0]["rows"]
        }

    client.force_login(supervisor)
    page = client.get(reverse("dashboard"))
    assert page.context["board"].key == "desk-oversight"
    assert {r["label"] for r in page.context["details"]["work"]["rows"]} >= {
        accessioning.name,
        quality.name,
    }
    values = rows(supervisor)
    assert linked(supervisor, values["complaints-review"].url, now) == {decided.pk}
    assert linked(supervisor, values["complaints-over-age"].url, now) == {late.pk, other.pk}
    assert values["complaints-over-age"].count == 2
    assert linked(agent, rows(agent)["complaints-over-age"].url, now) == {late.pk}
    save_settings(
        actor=admin,
        waiting_on_client_days=7,
        complaint_days=4,
        expected_revision=0,
        reason="Review earlier.",
    )
    row = rows(agent)["complaints-over-age"]
    assert row.note == "More than 4 days" and row.count == 2
    assert linked(agent, row.url, now) == {late.pk, boundary.pk}


def test_tables_and_metrics_take_fixed_queries_for_twelve_teams_and_members(
    client, make_user, agent, accessioning, category, join
):
    colleague = make_user("member", "technical")
    join(agent, accessioning, lead=True)
    new_request(agent, category, team=accessioning, assignee=agent)

    client.force_login(agent)
    url = reverse("dashboard", query={**PARAMS, "team": accessioning.pk})
    client.get(url)  # Warm permissions and content types.

    def count():
        reading = dashboards.read(agent, {})
        with CaptureQueriesContext(connection) as captured:
            data = desk_oversight.details(reading, {"team": str(accessioning.pk)})
        assert all(measure.get("figures") for measure in data["performance"])
        with CaptureQueriesContext(connection) as page_queries:
            page = client.get(url)
        assert page.status_code == 200 and page.context["details"]["work"]
        return len(captured), len(page_queries), data

    baseline, one_team, _ = count()
    join(colleague, accessioning)
    for index in range(11):
        team = Team.objects.create(slug=f"desk-{index}", name=f"Desk {index}")
        join(agent, team, lead=True)
        join(colleague, team)
        new_request(agent, category, team=team, assignee=colleague)
    after, twelve_teams, data = count()
    assert one_team == twelve_teams
    assert len(data["work"]["rows"]) == len(data["ages"]["rows"]) == 12
    assert len(data["members"]["rows"]) == 2
    # Team and member directories, five grouped queries, four role reads and
    # three weekly measures. Each table and measure gets its own savepoint.
    assert after == baseline == 14 + 2 * 7
    assert len(data["overdue_work"]["rows"]) == 12


def test_one_grouped_query_fails_without_hiding_other_figures(
    client, agent, accessioning, join, monkeypatch, caplog
):
    join(agent, accessioning, lead=True)
    client.force_login(agent)

    def fail(*args):
        raise RuntimeError("synthetic private message")

    monkeypatch.setattr(lists, "waiting_for_answer", fail)
    page = client.get(reverse("dashboard"), PARAMS)
    assert page.status_code == 200 and "Could not be counted" in page.text
    assert "synthetic private message" not in caplog.text + page.text
    data = page.context["details"]
    assert data["work"] is None
    assert data["members"]["rows"] and data["ages"]["rows"] and data["overdue_work"]["rows"]
    assert all(metric["figures"] for metric in data["performance"])


def test_team_groups_and_links_use_scoped_tickets_and_their_own_days(
    regional_network, client, category, settings
):
    from region_access.models import RegionGrant, RegionPolicy

    settings.TIME_ZONE = "UTC"
    admin = regional_network.admin
    north, south = [regional_network.teams[key] for key in ("NORTH", "SOUTH")]
    category.is_complaint = True
    category.default_team = north
    category.save()
    template = RequestTemplate.objects.create(
        key="regional-review", name="Review", category=category
    )
    step(template, 1, admin, target_hours=1)
    task_due = date(2026, 1, 8)
    # January 1 in Toronto but January 2 in Sydney. By the reading, both are on January 9.
    with happened_at(datetime(2026, 1, 2, 2, tzinfo=UTC)):
        older = staff_raise(admin, template, {}, country="CA")
        category.default_team = south
        category.save()
        newer = staff_raise(admin, template, {}, country="CA")
        outside = staff_raise(admin, template, {}, country="AU")
        work = {
            ticket.pk: tasks.add(
                actor=admin,
                ticket=ticket,
                expected_revision=ticket.revision,
                team=task_team,
                title="Check the regional review",
                due_date=task_due,
            )
            for ticket, task_team in ((older, south), (newer, north), (outside, south))
        }
    RegionGrant.objects.create(
        user=admin, region=regional_network.regions["NORTH"], granted_by=admin
    )
    RegionPolicy.objects.create(is_enabled=True)
    save_settings(
        actor=admin,
        waiting_on_client_days=7,
        complaint_days=7,
        expected_revision=0,
        reason="A week to decide.",
    )
    now = datetime(2026, 1, 9, 6, tzinfo=UTC)
    client.force_login(admin)
    with happened_at(now):
        page = client.get(reverse("dashboard"), PARAMS)
        rows = {item.row.key: item for item in page.context["queues"]}
        row = rows["complaints-over-age"]
        assert row.count == 1 and row.params["age_min"] == 8 and row.oldest_age == "8 days ago"
        assert linked(admin, row.url, now) == {older.pk}
        details = page.context["details"]
        for key in ("work", "ages"):
            labs = [row["laboratory"] for row in details[key]["rows"]]
            assert labs == sorted(labs)
            assert all(name in page.text for name in labs)
        assert sum(row["cells"][0]["count"] for row in details["work"]["rows"]) == 2
        ages = {row["label"]: row["cells"] for row in details["ages"]["rows"]}
        assert sum(cell["count"] for cells in ages.values() for cell in cells) == 2
        for team, ticket, index in [(north, older, 2), (south, newer, 1)]:
            cell = ages[team.name][index]
            assert cell["count"] == 1
            assert "age_min=" in cell["url"] and "age_max=" in cell["url"]
            assert linked(admin, cell["url"], now) == {ticket.pk}
        deadlines = {row["label"]: row["cells"] for row in details["overdue_work"]["rows"]}
        for team, approval_ticket, task_ticket in (north, older, newer), (south, newer, older):
            approval, task = deadlines[team.name]
            assert approval["count"] == task["count"] == 1
            assert [entry.pk for entry in client.get(approval["url"]).context["page_obj"]] == [
                waiting(approval_ticket).pk
            ]
            assert [entry.pk for entry in client.get(task["url"]).context["page_obj"]] == [
                work[task_ticket.pk].pk
            ]
    # Earlier that morning it is already January 9 in Sydney. The due date is
    # still current in Toronto. The Sydney ticket's task is assigned to North.
    with happened_at(now - timedelta(hours=4)):
        page = client.get(reverse("dashboard"), PARAMS)
        deadlines = {
            row["label"]: row["cells"] for row in page.context["details"]["overdue_work"]["rows"]
        }
        for team, task_count in (north, 1), (south, 0):
            task = deadlines[team.name][1]
            assert task["count"] == task_count
            assert client.get(task["url"]).context["page_obj"].paginator.count == task_count
