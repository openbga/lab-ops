"""Complaint and ticket trends use unrestricted tickets only, including after a change."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from clients.models import Client
from core.lists import list_rows
from core.models import AuditEvent
from core.modules import ModuleOff
from desk.models import ServiceRequest
from jobs.models import Notice
from nonconformance import trends
from nonconformance.models import Capa, Trend, TrendCount, TrendDecision, TrendRule
from nonconformance.trend_views import trend_list_query
from taxonomy.models import RequestCategory

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


@pytest.fixture
def ticket(agent, plain_category, quality_team):
    def make(category=plain_category, *, at=None, **values):
        row = ServiceRequest.objects.create(
            category=category,
            subject="Synthetic question",
            channel="phone",
            team=quality_team,
            created_by=agent,
            **values,
        )
        row.number = f"REQ-{row.pk:06d}"
        row.created_at = at or row.created_at
        row.save(update_fields=["number", "created_at"])
        return row

    return make


def create(actor, *categories, **changes):
    values = dict(
        name="Repeat questions",
        ticket_kind="ticket",
        categories=[c.pk for c in categories],
        grouping="category",
        period_days=7,
        threshold=2,
    )
    return trends.create_rule(actor=actor, **(values | changes))


def reading(*records):
    return trends.ticket_reading([ticket.pk for ticket in records])


def test_per_category_and_complaint_flag(ticket, lead, agent, plain_category, complaint_category):
    first = ticket(is_complaint=True)
    second = ticket(is_complaint=True)
    third = ticket()
    fourth = ticket(complaint_category, is_complaint=True)
    rule, (trend,) = create(lead, plain_category, complaint_category, ticket_kind="complaint")
    assert trend.group_label == "Service / Question"
    assert list(trends.counted_tickets(agent, trend)) == [first, second]
    assert trends.count_trends()["trends"] == 0
    # Corrections never transfer a counted ticket to a second group.
    ServiceRequest.objects.filter(pk=first.pk).update(category=complaint_category)
    assert trends.count_trends()["trends"] == 0
    fifth = ticket(complaint_category, is_complaint=True)
    assert trends.count_trends()["trends"] == 1
    later = Trend.objects.exclude(pk=trend.pk).get()
    assert list(trends.counted_tickets(lead, later)) == [fourth, fifth]
    assert later.group_key == f"category:{complaint_category.pk}"
    assert not TrendCount.objects.filter(rule=rule, ticket=third).exists()
    assert trends.count_trends()["trends"] == 0


def test_client_groups_span_categories_but_skip_missing_clients(
    ticket,
    lead,
    clinic,
    plain_category,
    complaint_category,
    restricted_category,
):
    other = Client.objects.create(name=clinic.name, account_number="OTHER")
    first = ticket(client=clinic)
    second = ticket(complaint_category, client=clinic, is_complaint=True)
    ticket(client=other)
    ticket(restricted_category, client=other)
    ticket()
    ticket()
    _, (trend,) = create(lead, plain_category, complaint_category, grouping="client")
    assert trend.group_key == f"client:{clinic.pk}"
    assert list(trends.counted_tickets(lead, trend)) == [first, second]
    Client.objects.filter(pk=clinic.pk).update(name="New name")
    ticket(client=clinic)
    ticket(client=clinic)
    assert trends.count_trends()["trends"] == 0
    trends.record_no_capa(
        actor=lead,
        trend=trend,
        expected_revision=1,
        reading=reading(first, second),
        note="Reviewed separately.",
    )
    assert trends.count_trends()["trends"] == 1
    again = Trend.objects.get(decision="")
    assert again.group_key == trend.group_key and again.group_label != trend.group_label
    assert again.count == 2


def test_laboratory_day_and_rule_recount(ticket, lead, plain_category, settings):
    settings.TIME_ZONE = "America/New_York"
    now = datetime(2026, 3, 8, 19, tzinfo=ZoneInfo(settings.TIME_ZONE))
    rule, _ = create(lead, plain_category, period_days=1)
    first = ticket(at=now.replace(hour=0))
    ticket(at=first.created_at - timedelta(microseconds=1))
    second = ticket(at=now)
    ticket(at=now + timedelta(seconds=1))
    with timezone.override("Asia/Tokyo"):
        (trend,) = trends.count_rule(rule, now=now, actor=lead)
    assert list(trends.counted_tickets(lead, trend)) == [first, second]
    assert trend.counted_from == now.date()


def test_new_rule_refuses_groups_inactive_and_restricted_categories(
    client,
    lead,
    agent,
    portal,
    plain_category,
    group,
    restricted_category,
):
    path = reverse("nonconformance:trend-rule-create") + "?tickets=1"
    for user in (portal, agent):
        client.force_login(user)
        assert client.get(path).status_code == 403
        with pytest.raises(PermissionDenied):
            create(user, plain_category)
    client.force_login(lead)
    form = client.get(path).context["form"]
    assert list(form.fields["categories"].choices) == [(plain_category.pk, "Service / Question")]
    RequestCategory.objects.filter(pk=plain_category.pk).update(is_active=False)
    for categories in ((), (restricted_category,), (plain_category,), (group,)):
        with pytest.raises(ValidationError):
            create(lead, *categories)
    with pytest.raises(ValidationError):
        create(lead, plain_category, grouping="area")
    assert not TrendRule.objects.exists()


def test_new_restriction_rechecks_decision_history_and_queue(
    client,
    ticket,
    lead,
    lead2,
    agent,
    plain_category,
    restricted_category,
):
    first, second, third = ticket(), ticket(), ticket()
    rule, (trend,) = create(lead, plain_category)
    notice = Notice.objects.get(topic=trends.TOPIC, object_id=trend.pk, recipient=lead2)
    event = AuditEvent.objects.get(action="trend.reached")
    assert "count" not in event.after and "ticket_ids" not in event.after
    detail = reverse("nonconformance:trend-detail", args=[trend.pk])
    decision = reverse("nonconformance:trend-decision", args=[trend.pk])
    client.force_login(lead)
    data = {
        "expected_revision": 1,
        "reading": client.get(decision).context["form"].initial["reading"],
        "decision": "no_capa",
        "note": "Resolved independently.",
    }
    ServiceRequest.objects.filter(pk=first.pk).update(category=restricted_category)
    page = client.post(decision, data)
    assert trends.TREND_STALE in page.content.decode() and data["note"] in page.content.decode()
    assert Trend.objects.get().is_waiting
    for user in (lead, agent):
        client.force_login(user)
        page = client.get(detail)
        assert first.number not in page.content.decode() and second.number in page.content.decode()
        assert page.context["trend"].visible_count == 2
        assert list_rows({}, **trend_list_query(user)).get().visible_count == 2
    ServiceRequest.objects.filter(pk=second.pk).update(category=restricted_category)
    assert client.get(detail).status_code == 404
    assert not list_rows({}, **trend_list_query(lead)).exists()
    assert trends.prepare_trend_notice(notice) is None
    with pytest.raises(Http404):
        trends.record_no_capa(
            actor=lead, trend=trend, expected_revision=1, reading=reading(third), note="No action."
        )
    assert not Capa.objects.exists()
    ticket()
    ticket()
    assert trends.count_trends()["trends"] == 1
    assert AuditEvent.objects.filter(action="trend.withdrawn").count() == 1
    trend.refresh_from_db()
    assert trend.decision == TrendDecision.WITHDRAWN
    assert trend.counted.count() == 3 and trend.count == 3
    replacement = Trend.objects.get(rule=rule, decision="")
    assert replacement.count == 2
    assert trend.decided_at <= replacement.reached_at
    assert trends.count_trends()["trends"] == 0


def test_category_restriction_before_and_after_capa(
    client,
    ticket,
    lead,
    plain_category,
    clinic,
    module_on,
):
    first = ticket(client=clinic)
    ticket(client=clinic)
    rule, (trend,) = create(lead, plain_category, grouping="client")
    client.force_login(lead)
    path = reverse("nonconformance:trend-capa", args=[trend.pk])
    data = client.get(path).context["form"].initial
    assert first.number not in data["problem"] and clinic.name not in data["title"]
    assert client.post(path, data).status_code == 302
    capa = Capa.objects.get()
    url = reverse("nonconformance:capa-detail", args=[capa.pk])
    assert client.get(url).context["trends"][0].pk == trend.pk
    RequestCategory.objects.filter(pk=plain_category.pk).update(is_restricted=True)
    ticket(client=clinic)
    ticket(client=clinic)
    assert trends.count_trends()["trends"] == 0
    assert not client.get(url).context["trends"]
    assert not trends.staff_trends(lead).exists()
    assert Trend.objects.get().capa == capa
    module_on.is_enabled = False
    module_on.save()
    assert client.get(path).status_code == 404
    assert trends.count_trends()["rules"] == 0
    with pytest.raises(ModuleOff):
        create(lead, plain_category, name="Ignored")


def test_database_keeps_ticket_history(ticket, lead, plain_category):
    first, second = ticket(), ticket()
    rule, (trend,) = create(lead, plain_category)
    for obj, changes in [
        (rule, {"categories": [{"id": 99, "label": "Changed"}]}),
        (rule, {"ticket_kind": "complaint"}),
        (trend, {"ticket_group": "Changed"}),
        (trend.counted.get(ticket=first), {"ticket": second}),
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            type(obj).objects.filter(pk=obj.pk).update(**changes)


def test_older_worker_can_still_write_nonconformance_rules(lead):
    state = MigrationExecutor(connection).loader.project_state(
        [("nonconformance", "0011_capa_origin_audit")]
    )
    old_rules = state.apps.get_model("nonconformance", "TrendRule")
    rule = old_rules.objects.create(
        name="Old rule",
        grouping="all",
        sources=[],
        period_days=14,
        threshold=3,
        created_by_id=lead.pk,
    )
    current = TrendRule.objects.get(pk=rule.pk)
    assert current.ticket_kind == "" and current.categories == []
    assert trends.count_trends()["rules"] == 1


def test_restricting_the_original_category_after_a_move(
    ticket,
    lead,
    agent,
    plain_category,
    complaint_category,
    clinic,
):
    moved = ticket(client=clinic)
    left = ticket(complaint_category, client=clinic)
    right = ticket(complaint_category, client=clinic)
    _, (trend,) = create(lead, plain_category, complaint_category, grouping="client")
    ServiceRequest.objects.filter(pk=moved.pk).update(category=complaint_category)
    assert trends.staff_trends(lead).get().visible_count == 3
    RequestCategory.objects.filter(pk=plain_category.pk).update(is_restricted=True)
    assert trend.counted.get(ticket=moved).counted_category_id == plain_category.pk
    assert list(trends.counted_tickets(agent, trend)) == [left, right]
    assert trends.staff_trends(lead).get().visible_count == 2
    with pytest.raises(ValidationError, match="changed after"):
        trends.record_no_capa(
            actor=lead,
            trend=trend,
            expected_revision=1,
            reading=reading(moved, left, right),
            note="Review complete.",
        )
    trends.record_no_capa(
        actor=lead,
        trend=trend,
        expected_revision=1,
        reading=reading(left, right),
        note="Review complete.",
    )


@pytest.mark.django_db(transaction=True)
def test_count_skips_concurrent_ticket_move(ticket, lead, plain_category, restricted_category):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    create(lead, plain_category)
    moving = ticket()
    ticket()

    def count():
        try:
            return trends.count_trends()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        ServiceRequest.objects.filter(pk=moving.pk).update(category=restricted_category)
        assert pool.submit(count).result(timeout=15)["busy"] == 1
    assert trends.count_trends()["trends"] == 0
    ticket()
    assert trends.count_trends()["trends"] == 1
    assert not TrendCount.objects.filter(ticket=moving).exists()


def test_pending_groups_recount_in_bulk(
    ticket, lead, plain_category, django_assert_max_num_queries
):
    for number in range(30):
        clinic = Client.objects.create(name=f"Example {number}")
        ticket(client=clinic)
        ticket(client=clinic)
    rule, reached = create(lead, plain_category, grouping="client")
    assert len(reached) == 30
    with django_assert_max_num_queries(8):
        assert trends.count_rule(rule, now=timezone.now(), actor=lead) == []
    scoped = trends.staff_trends(lead)
    with django_assert_max_num_queries(1):
        assert len(list(scoped.order_by("visible_count"))) == 30


def test_reverse_refuses_ticket_rule(lead, plain_category):
    from importlib import import_module

    rule, _ = create(lead, plain_category)
    migration = import_module("nonconformance.migrations.0012_ticket_trends")
    with pytest.raises(DatabaseError, match="0012 cannot be reversed"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(migration.REVERSE)
    assert TrendRule.objects.get(pk=rule.pk).categories == rule.categories
