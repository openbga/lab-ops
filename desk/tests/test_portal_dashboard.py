"""Ticket previews, totals and attention notices on the client portal home."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.grant_ends import database_today, end_of
from clients.models import PortalAccess
from core.models import AccessCapacity, AccessKind, AccessRecord
from desk import portal_dashboard
from desk.models import EntryKind, ServiceRequest, Status
from desk.services import add_entry, assign, create_request, withdraw_reply
from jobs.models import JobSettings

from .test_portal import main, raise_staff, set_status
from .test_portal import no_access as no_access
from .test_portal import scoped as scoped
from .test_portal import west_site as west_site
from .test_portal import whole as whole

pytestmark = pytest.mark.django_db


def home(client):
    response = client.get(reverse("portal:home"))
    assert response.status_code == 200
    return response


def opens(client, ticket):
    return client.get(reverse("portal:request-detail", args=[ticket.number]))


def replies(client):
    return home(client).context["queues"]["new_replies"]


def entry(actor, ticket, kind=EntryKind.REPLY):
    ticket.refresh_from_db()
    return add_entry(
        actor=actor,
        request=ticket,
        kind=kind,
        body="Synthetic reply or note",
        expected_revision=ticket.revision,
    )


def test_portal_has_its_own_section_links_and_no_staff_menu(client, whole):
    client.force_login(whole)
    response = home(client)
    markup = response.content.decode()
    assert 'aria-label="On this page"' in markup
    assert 'aria-controls="vr-context"' not in markup
    sections = response.context["portal_sections"]
    assert len(sections) >= 4
    for anchor, _ in sections:
        assert f'href="#{anchor}"' in markup
        assert f'id="{anchor}"' in markup


@pytest.mark.parametrize(
    ("language", "heading", "status"),
    [
        ("en", "Open tickets", "With the laboratory"),
        ("zh-hans", "未结工单", "实验室处理中"),
        ("hi", "खुले टिकट", "प्रयोगशाला के पास"),
        ("es", "Tickets abiertos", "En el laboratorio"),
        ("ar", "التذاكر المفتوحة", "لدى المختبر"),
        ("fr", "Tickets ouverts", "Au laboratoire"),
        ("bn", "খোলা টিকিট", "পরীক্ষাগারে আছে"),
        ("pt", "Tickets abertos", "No laboratório"),
        ("id", "Tiket terbuka", "Di laboratorium"),
        ("ur", "کھلے ٹکٹ", "لیبارٹری کے پاس"),
    ],
)
def test_queue_links_headings_and_status_follow_the_account_language(
    client, whole, agent, category, clinic, water, language, heading, status
):
    # Labels change, even when a ticket subject and a team name match catalog entries.
    ticket = raise_staff(agent, category, clinic, subject="New ticket")
    ticket.team.name = "The laboratory"
    ticket.team.save(update_fields=["name"])
    hidden = raise_staff(agent, category, water, subject="Other organization")
    client.force_login(whole)
    client.post(reverse("account-language"), {"language": language})
    page = home(client)
    html = main(page)
    assert f'href="#portal-requests-heading">{heading}</a>' in html
    assert f'id="portal-requests-heading">{heading}</h2>' in html
    assert f"{status}</span>" in html
    assert ">New ticket</td>" in html and ">The laboratory</td>" in html
    assert hidden.number not in html and hidden.subject not in html
    assert [row.pk for row in page.context["queues"]["open"].rows] == [ticket.pk]


@pytest.mark.parametrize(
    ("language", "singular", "plural"),
    [
        ("es", ("1 ticket abierto", "Verlo</a>"), ("2 tickets abiertos", "Verlos</a>")),
        ("hi", ("1 खुला टिकट", "1 टिकट के लिए"), ("2 खुले टिकट", "2 टिकटों के लिए")),
    ],
)
def test_translated_open_counts_and_waiting_prompts(
    client, whole, agent, category, clinic, language, singular, plural
):
    client.force_login(whole)
    client.post(reverse("account-language"), {"language": language})
    for count, prompt in (singular, plural):
        set_status(raise_staff(agent, category, clinic), Status.WAITING_CLIENT)
        html = main(home(client))
        assert count in html and prompt in html


def test_translated_empty_and_failed_queues_are_distinct(client, whole, monkeypatch):
    client.force_login(whole)
    client.post(reverse("account-language"), {"language": "es"})
    empty = main(home(client))
    assert "No hay tickets abiertos" in empty and "No hay respuestas nuevas" in empty

    def unavailable(*args, **kwargs):
        raise RuntimeError("Queue unavailable")

    monkeypatch.setattr(portal_dashboard, "list_rows", unavailable)
    html = main(home(client))
    assert "No se pudo obtener el total" in html
    assert "No hay tickets abiertos" not in html
    url = reverse("portal:request-list", query={"approval": "mine"})
    assert f'href="{url}">Consultar aprobaciones</a>' in html


def test_every_declared_queue_matches_its_list_under_site_raiser_and_category_scope(
    client,
    agent,
    category,
    privacy_category,
    clinic,
    clinic_site,
    join,
    west_site,
    water,
    water_site,
    scoped,
):
    waiting = set_status(
        raise_staff(agent, category, clinic, clinic_site, "Waiting at Main"), Status.WAITING_CLIENT
    )
    resolved = set_status(
        raise_staff(agent, category, clinic, clinic_site, "Resolved at Main"), Status.RESOLVED
    )
    privacy_category.client_may_raise = True
    privacy_category.save(update_fields=["client_may_raise"])
    own = create_request(
        actor=scoped,
        category=privacy_category,
        subject="My restricted ticket",
        first_entry_kind=EntryKind.REPLY,
        first_entry_body="Please help.",
        channel="portal",
        site=clinic_site,
    )
    join(agent, own.team)
    entry(agent, own)
    ServiceRequest.objects.filter(pk=own.pk).update(site=west_site)
    hidden = [
        raise_staff(agent, category, clinic, west_site, "Hidden at West"),
        raise_staff(agent, category, water, water_site, "Hidden at another client"),
        raise_staff(agent, privacy_category, clinic, clinic_site, "Hidden restricted ticket"),
    ]
    for ticket in hidden:
        set_status(ticket, Status.WAITING_CLIENT)
    client.force_login(scoped)
    page = home(client)
    assert "no-store" in page.headers["Cache-Control"]
    assert {q.key for q in portal_dashboard.QUEUES} == set(page.context["queues"])
    visible = {
        "waiting": {waiting.pk},
        "decisions": set(),
        "new_replies": {waiting.pk, resolved.pk, own.pk},
        "open": {waiting.pk, own.pk},
        "resolved": {resolved.pk},
    }
    for key, queue in page.context["queues"].items():
        response = client.get(queue.url)
        assert response.status_code == 200
        assert queue.count == response.context["page_obj"].paginator.count == len(visible[key])
        assert {ticket.pk for ticket in response.context["page_obj"]} == visible[key]
    for ticket in hidden:
        assert ticket.number not in main(page)
        assert ticket.subject not in main(page)
        assert opens(client, ticket).status_code == 404


def test_last_open_is_per_account_and_only_ticket_access_marks_it_read(
    client, make_user, agent, category, clinic, whole
):
    colleague = make_user("other_reader", client=clinic)
    PortalAccess.objects.create(user=colleague, client=clinic, whole_organization=True)
    ticket = raise_staff(agent, category, clinic)
    client.force_login(colleague)
    assert opens(client, ticket).status_code == 200
    AccessRecord.objects.create(
        account=whole,
        capacity=AccessCapacity.CLIENT,
        kind=AccessKind.TIMELINE,
        ticket_id=ticket.pk,
    )
    client.force_login(whole)
    assert [row.pk for row in replies(client).rows] == [ticket.pk]
    assert client.get(replies(client).url).context["page_obj"].paginator.count == 1
    listing = reverse("portal:request-list")
    assert "New reply</span>" in client.get(listing).text
    assert f"{ticket.number}/#conversation" in home(client).text
    assert opens(client, ticket).status_code == 200
    assert AccessRecord.objects.filter(
        account=whole, kind=AccessKind.TICKET, ticket_id=ticket.pk
    ).exists()
    assert replies(client).count == 0
    assert "New reply</span>" not in client.get(listing).text
    entry(agent, ticket, EntryKind.NOTE)
    entry(whole, ticket)
    assert replies(client).count == 0
    entry(agent, ticket)
    assert replies(client).count == 1
    client.force_login(colleague)
    assert replies(client).count == 1
    assert opens(client, ticket).status_code == 200
    assert replies(client).count == 0
    client.force_login(whole)
    assert replies(client).count == 1


def test_withdrawal_falls_back_to_latest_visible_reply_and_preserves_team_at_reply(
    client, agent, make_user, category, clinic, whole, accessioning, quality
):
    ticket = raise_staff(agent, category, clinic, team=accessioning)
    old = ticket.entries.get(kind=EntryKind.REPLY)
    assign(actor=agent, request=ticket, expected_revision=ticket.revision, team=quality)
    latest = entry(agent, ticket)
    client.force_login(whole)
    row = replies(client).rows[0]
    assert (row.reply_team, row.new_reply_at) == (quality.name, latest.created_at)
    supervisor = make_user("reader_supervisor", "supervisor")
    ticket.refresh_from_db()
    withdraw_reply(
        actor=supervisor, entry=latest, reason="Wrong detail", expected_revision=ticket.revision
    )
    row = replies(client).rows[0]
    assert (row.reply_team, row.new_reply_at) == (accessioning.name, old.created_at)
    ticket.refresh_from_db()
    withdraw_reply(
        actor=supervisor, entry=old, reason="Superseded", expected_revision=ticket.revision
    )
    assert replies(client).count == 0


def test_previews_are_bounded_sorted_by_reply_time_and_keep_full_counts(
    client, agent, category, clinic, whole, django_assert_max_num_queries
):
    tickets = [
        raise_staff(agent, category, clinic, subject=f"Synthetic ticket {n}") for n in range(11)
    ]
    resolved = set_status(
        raise_staff(agent, category, clinic, subject="Resolved ticket"), Status.RESOLVED
    )
    tickets.append(resolved)
    # A note makes the first ticket recently updated without making its reply recent.
    entry(agent, tickets[0], EntryKind.NOTE)
    client.force_login(whole)
    with CaptureQueriesContext(connection) as reading:
        initial = home(client).context["queues"]
    assert initial["new_replies"].count == 12
    assert [row.pk for row in initial["new_replies"].rows] == [row.pk for row in tickets[-5:][::-1]]
    assert initial["open"].count == 11
    assert len(initial["open"].rows) == 10
    assert initial["open"].rows[0].pk == tickets[0].pk
    for n in range(30):
        raise_staff(agent, category, clinic, subject=f"Additional synthetic ticket {n}")
    with django_assert_max_num_queries(45), CaptureQueriesContext(connection) as expanded:
        queues = home(client).context["queues"]
    assert len(reading) == len(expanded)
    assert queues["open"].count == 41
    assert queues["new_replies"].count == 42
    response = client.get(queues["new_replies"].url, {"replies": "new", "page": 2})
    assert response.context["page_obj"].paginator.count == 42
    assert response.context["page_obj"].number == 2
    filtered = client.get(queues["new_replies"].url, {"replies": "new", "status": "resolved"})
    assert [row.pk for row in filtered.context["page_obj"]] == [resolved.pk]
    rejected = client.get(reverse("portal:request-list"), {"replies": "invalid"})
    assert rejected.context["filter_form"].errors["replies"]
    assert not list(rejected.context["page_obj"])


def test_resolved_date_follows_policy_in_lab_time_and_omits_ineligible_complaints(
    client, settings, agent, category, clinic, whole
):
    settings.TIME_ZONE = "America/New_York"
    standard = set_status(
        raise_staff(agent, category, clinic, subject="Resolution one"), Status.RESOLVED
    )
    complaint = set_status(
        raise_staff(agent, category, clinic, subject="Resolution two"), Status.RESOLVED
    )
    stored = datetime(2026, 11, 1, 2, tzinfo=UTC)
    ServiceRequest.objects.filter(pk__in=[standard.pk, complaint.pk]).update(resolved_at=stored)
    ServiceRequest.objects.filter(pk=complaint.pk).update(is_complaint=True)
    client.force_login(whole)
    page = home(client)
    assert "A reply reopens a resolved ticket." in main(page)
    assert all(
        not getattr(row, "auto_close_day", None) for row in page.context["queues"]["resolved"].rows
    )
    JobSettings.objects.update_or_create(pk=1, defaults={"close_resolved_after_days": 3})
    page = home(client)
    rows = {row.pk: row for row in page.context["queues"]["resolved"].rows}
    assert rows[standard.pk].auto_close_day == timezone.localdate(
        stored + timedelta(days=3), timezone.get_default_timezone()
    )
    assert rows[standard.pk].auto_close_day.isoformat() == "2026-11-03"
    assert not getattr(rows[complaint.pk], "auto_close_day", None)
    assert "complaint" not in main(page).lower()


@pytest.mark.parametrize("days", [-1, 0, 30, 31])
def test_only_the_accounts_current_grant_warns_on_its_last_day_or_within_thirty_days(
    client, whole, no_access, days
):
    expiry = database_today() + timedelta(days=days)
    grant = PortalAccess.objects.get(user=whole)
    grant.ends_at = end_of(expiry)
    grant.save(update_fields=["ends_at"])
    client.force_login(whole)
    page = home(client)
    assert page.context["access_last_day"] == (expiry if 0 <= days <= 30 else None)
    assert ("Portal access ends" in main(page)) is (0 <= days <= 30)
    client.force_login(no_access)
    assert home(client).context["access_last_day"] is None


def test_a_queue_failure_leaves_the_other_queues_and_links_intact(
    client, monkeypatch, agent, category, clinic, whole
):
    raise_staff(agent, category, clinic)
    original = portal_dashboard.list_rows

    def fail_new_replies(params, **query):
        if params.get("replies") == "new":
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 / 0")
        return original(params, **query)

    monkeypatch.setattr(portal_dashboard, "list_rows", fail_new_replies)
    client.force_login(whole)
    page = home(client)
    assert "Could not be counted" in main(page)
    queues = page.context["queues"]
    assert queues["new_replies"].failed
    assert queues["open"].count == 1
    assert client.get(queues["new_replies"].url).context["page_obj"].paginator.count == 1


def test_portal_closing_date_uses_the_performing_laboratory_through_daylight_saving(
    regional_network, client, category, clinic, whole, settings
):
    settings.TIME_ZONE = "UTC"
    category.default_team = regional_network.teams["NORTH"]
    category.save()
    ticket = raise_staff(regional_network.admin, category, clinic, country="CA")
    # March 6 at 23:30 in Toronto, then seven local days across the spring change.
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status=Status.RESOLVED, resolved_at=datetime(2026, 3, 7, 4, 30, tzinfo=UTC)
    )
    JobSettings.objects.update_or_create(pk=1, defaults={"close_resolved_after_days": 7})
    client.force_login(whole)
    page = home(client)
    [row] = page.context["queues"]["resolved"].rows
    assert row.resolved_day.isoformat() == "2026-03-06"
    assert row.auto_close_day.isoformat() == "2026-03-13"
    assert "6 March 2026" in main(page) and "13 March 2026" in main(page)
