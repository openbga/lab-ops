"""Monthly counts use immutable events and answer evidence within current ticket scope."""

from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from approvals import client_workflow, workflow
from approvals.tests.test_runtime import correct, details, step, threshold, waiting
from clients.models import Client
from desk.approval_reporting import REPORT_SLUGS, ApprovalReports
from desk.models import ServiceRequest
from desk.story import happened_at
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy
from request_forms.models import FieldKind, FieldValue, RequestTemplate
from request_forms.tests.test_values import staff_raise
from ticket_tasks.models import Task

from .test_reporting import END, HOUR, MONTH, START, TICK

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def deployment(settings):
    settings.TIME_ZONE = "America/New_York"


@pytest.fixture
def supervisor(make_user):
    return make_user("reviewer", "supervisor")


@pytest.fixture
def form(sample_category):
    return make_form(sample_category, "Pickup")


def make_form(category, name):
    template = RequestTemplate.objects.create(name=name, key=name.lower(), category=category)
    template.reporting_field = template.fields.create(
        key="count", label="Quantity", kind=FieldKind.NUMBER, whole_number=False
    )
    template.save()
    return template


def tables(user, now=END):
    reader = ApprovalReports(user, now=now)
    return {t.slug: t for t in reader.tables(reader.month(MONTH))}


def decide(ticket, actor, outcome="approved"):
    return workflow.decide(
        **details(ticket, actor), outcome=outcome, reason="Private decision note"
    )


def task(ticket, team, actor, *, finished=None, outcome="done", due=MONTH):
    record = Task.objects.create(
        ticket=ticket, team=team, created_by=actor, title="Private task", due_date=due
    )
    if finished:
        Task.objects.filter(pk=record.pk).update(
            finished_at=finished, finished_by=actor, result="Private result", outcome=outcome
        )


def test_access_and_empty_tables(supervisor, agent, clinic_portal, make_user, join, accessioning):
    join(clinic_portal, accessioning, lead=True)
    for user in (agent, clinic_portal, make_user("inactive", "admin", is_active=False)):
        with pytest.raises(PermissionDenied):
            ApprovalReports(user, now=END)
    reader = ApprovalReports(supervisor, now=END)
    with pytest.raises(KeyError):
        reader.export(reader.month(MONTH), "tickets-team")
    reports = tables(supervisor)
    assert tuple(reports) == REPORT_SLUGS
    assert all(t.group_count == 0 and not t.rows for t in reports.values())


def test_saved_plans_and_decision_dates(form, agent, supervisor, clinic, quality):
    with happened_at(START):
        plain = staff_raise(agent, form, {"count": 5}, client=clinic)
        task(plain, quality, agent)
        plain = client_workflow.request_change(
            actor=supervisor,
            ticket=plain,
            expected_revision=plain.revision,
            name="Private change",
            instructions="Private instructions",
        )
        client_workflow.record_external(
            **details(plain, supervisor),
            outcome="approved",
            reason="Private",
            received_from="Private person",
            received_via="Private channel",
        )
    first = step(form, 1, supervisor, target_hours=2)
    second = step(form, 2, supervisor, conditions=threshold(form))
    with happened_at(START - HOUR):
        older = staff_raise(agent, form, {"count": 1}, client=clinic)
    with happened_at(START):
        decide(older, supervisor, "declined")
        ticket = staff_raise(agent, form, {"count": 2})
        task(ticket, quality, agent)
    with happened_at(START + 25 * HOUR + TICK):
        decide(ticket, supervisor, "changes")
    with happened_at(END - HOUR):
        later = staff_raise(agent, form, {"count": 5})
    with happened_at(END):
        decide(later, supervisor)
    form.approval_steps.filter(pk__in=[first.pk, second.pk]).update(active=False)
    with timezone.override("Asia/Tokyo"):
        report = tables(supervisor)
    assert report["requests-form"].rows == (("Pickup", 2),)
    assert report["approval-steps"].rows == (
        ("Pickup", "Review 1 (review-1)", 0, 1, 1, 0, 0, 1, "13:00:00.0000005", "25:00:00.000001"),
        ("Pickup", "Review 2 (review-2)", 0, 0, 0, 0, 1, 0, None, None),
    )
    assert report["approval-client"].rows == (
        ("Pickup", clinic.name, 0, 0, 1),
        ("Pickup", "No client organization", 0, 1, 0),
    )
    assert report["approval-tasks"].rows == (("Pickup", quality.name, 1, 0),)
    assert report["approval-totals"].rows == (
        (
            "Pickup",
            "Review 1 (review-1)",
            "Quantity (count)",
            "Approved with changes",
            1,
            Decimal(2),
        ),
        ("Pickup", "Review 1 (review-1)", "Quantity (count)", "Declined", 1, Decimal(1)),
    )


def test_deadlines_count_once_in_due_month_even_if_still_waiting_or_superseded(
    form, agent, supervisor
):
    step(form, 1, supervisor, conditions=threshold(form), target_hours=1)
    with happened_at(START - HOUR):
        pending = staff_raise(agent, form, {"count": 5})
        exact = staff_raise(agent, form, {"count": 5})
        replaced = staff_raise(agent, form, {"count": 5})
        withdrawn = staff_raise(agent, form, {"count": 5})
    with happened_at(START):
        decide(exact, supervisor)
        workflow.withdraw(**details(withdrawn, supervisor), reason="No longer needed")
    assert tables(supervisor, START)["approval-steps"].rows == (
        ("Pickup", "Review 1 (review-1)", 1, 0, 0, 1, 0, 0, "1:00:00", "1:00:00"),
    )
    with happened_at(START + TICK):
        correct(replaced, agent, count=1)
    expected = (("Pickup", "Review 1 (review-1)", 1, 0, 0, 1, 1, 2, "1:00:00", "1:00:00"),)
    assert tables(supervisor, START + TICK)["approval-steps"].rows == expected
    with happened_at(END):
        decide(pending, supervisor)
    assert tables(supervisor)["approval-steps"].rows == expected
    reader = ApprovalReports(supervisor, now=END)
    december = reader.export(reader.month(date(2026, 12, 1)), "approval-steps")
    assert tuple(december.rows) == (
        ("Pickup", "Review 1 (review-1)", 1, 0, 0, 0, 0, 0, "722:00:00", "722:00:00"),
    )


def test_tasks_open_at_cutoff_and_done_late_by_task_team(form, agent, supervisor, quality):
    step(form, 1, supervisor)
    step(form, 2, supervisor)
    with happened_at(START - HOUR):
        ticket = staff_raise(agent, form, {})
        task(ticket, quality, agent, finished=START - TICK, due=date(2026, 10, 30))
        task(ticket, quality, agent, finished=START, due=date(2026, 10, 31))
        task(ticket, quality, agent, finished=START + 24 * HOUR)  # still Nov 1 after DST
        task(ticket, quality, agent, finished=START + 25 * HOUR)
        task(ticket, quality, agent, finished=END - TICK, due=None)
        task(ticket, quality, agent, finished=END - TICK, outcome="cancelled")
        task(ticket, quality, agent, finished=END, outcome="cancelled")
        task(ticket, quality, agent, finished=END + HOUR)
        task(ticket, quality, agent)
    with happened_at(END):
        task(ticket, quality, agent)
    with timezone.override("Asia/Tokyo"):
        assert tables(supervisor)["approval-tasks"].rows == (("Pickup", quality.name, 3, 2),)
        assert tables(supervisor, START)["approval-tasks"].rows == (("Pickup", quality.name, 7, 1),)
    west = PerformingLaboratory.objects.create(
        name="Other", code="OTHER", timezone="America/Los_Angeles"
    )
    ServiceRequest.objects.filter(pk=ticket.pk).update(laboratory=west)
    assert tables(supervisor)["approval-tasks"].rows == (("Pickup", quality.name, 3, 0),)


def test_encrypted_totals_at_each_decision_keep_pinned_field_and_exact_value(
    settings, form, supervisor, agent, monkeypatch
):
    settings.DATA_ENCRYPTION_KEYS = {"test": b"a" * 32}
    step(form, 1, supervisor)
    other = form.fields.create(
        key="other", label="Quantity", kind=FieldKind.NUMBER, whole_number=False
    )
    with happened_at(START):
        ticket = staff_raise(agent, form, {"count": "10", "other": 57})
        first = waiting(ticket)
        correct(ticket, agent, count="-0.1")
        ticket = decide(ticket, supervisor, "declined")
        correct(ticket, agent, count="0.2")
        ticket = workflow.ask_again(**details(ticket, supervisor, first), reason="Reconsider")
        ticket = decide(ticket, supervisor)
        correct(ticket, agent, count="12345")
        for amount in ("0.1", 0, None):
            decide(staff_raise(agent, form, {"count": amount}), supervisor)
        form.reporting_field = other
        form.save()
        decide(staff_raise(agent, form, {"count": 80, "other": 42}), supervisor)
        form.reporting_field = None
        form.save()
        decide(staff_raise(agent, form, {"count": 300, "other": 51}), supervisor)
    form.fields.update(is_active=False)
    report = tables(supervisor)
    assert report["approval-client"].rows == (("Pickup", "No client organization", 6, 0, 1),)
    assert report["approval-totals"].rows == (
        ("Pickup", "Review 1 (review-1)", "Quantity (count)", "Approved", 3, Decimal("0.3")),
        ("Pickup", "Review 1 (review-1)", "Quantity (count)", "Declined", 1, Decimal("-0.1")),
        ("Pickup", "Review 1 (review-1)", "Quantity (other)", "Approved", 1, Decimal(42)),
    )
    form.fields.update(holds_patient_information=True)
    monkeypatch.setattr("desk.approval_reporting.read", lambda _: pytest.fail("Hidden answer read"))
    assert not tables(supervisor)["approval-totals"].rows
    reader = ApprovalReports(supervisor, now=END)
    assert not tuple(reader.export(reader.month(MONTH), "approval-totals").rows)


def test_historical_patient_flag_excludes_a_value_now_marked_ordinary(
    form, agent, supervisor, monkeypatch
):
    step(form, 1, supervisor)
    with happened_at(START):
        ticket = staff_raise(agent, form, {})
        field = form.reporting_field
        marked = FieldValue.objects.create(
            filled_form=ticket.filled_form,
            field=field,
            key=field.key,
            label=field.label,
            kind=field.kind,
            audience=field.audience,
            holds_patient_information=True,
            position=1,
            value="5643",
            entered_by=supervisor,
        )
        ask = waiting(ticket)
        decide(ticket, supervisor)
        assert marked.pk in ask.end.answer_ids
    monkeypatch.setattr("desk.approval_reporting.read", lambda _: pytest.fail("Hidden answer read"))
    assert not tables(supervisor)["approval-totals"].rows


def test_scope_applies_to_every_table_and_export(
    form, agent, supervisor, make_user, join, accessioning, quality, clinic, privacy_category
):
    admin = make_user("administrator", "admin")
    join(agent, accessioning, lead=True)
    step(form, 1, supervisor)
    other = Client.objects.create(name=clinic.name)

    def create(client):
        with happened_at(START):
            ticket = staff_raise(agent, form, {"count": 2}, client=client)
            task(ticket, quality, agent)
            return decide(ticket, supervisor)

    create(clinic)
    expected = tables(supervisor)
    assert all(t.rows for t in expected.values())
    restricted = create(other)
    ServiceRequest.objects.filter(pk=restricted.pk).update(category=privacy_category)
    for user in (agent, supervisor, admin):
        assert tables(user) == expected
    moved = create(other)
    assert tables(admin)["approval-client"].rows == (
        ("Pickup", f"{other.name} (organization #{other.pk})", 1, 0, 0),
        ("Pickup", f"{clinic.name} ({clinic.account_number})", 1, 0, 0),
    )
    lab = PerformingLaboratory.objects.create(name="West", code="WEST")
    ServiceRequest.objects.filter(pk=moved.pk).update(team=quality, laboratory=lab)
    assert tables(agent) == expected
    RegionPolicy.objects.create(is_enabled=True)
    for user in (supervisor, admin):
        assert all(not t.rows for t in tables(user).values())
        join(user, accessioning)
    for user in (agent, supervisor, admin):
        reader = ApprovalReports(user, now=END)
        assert tables(user) == expected
        for slug, table in expected.items():
            exported = reader.export(reader.month(MONTH), slug)
            assert exported.headers == table.headers
            assert tuple(exported.rows) == table.rows


def test_fixed_queries_for_each_page_and_unpaged_csv(
    agent, supervisor, sample_category, quality, monkeypatch, django_assert_num_queries
):
    monkeypatch.setattr("desk.reporting.PAGE_SIZE", 2)
    monkeypatch.setattr("desk.approval_reporting.PAGE_SIZE", 2)
    with happened_at(START):
        for name in ("B", "C", "A"):
            form = make_form(sample_category, name)
            step(form, 1, supervisor)
            for value in (1, 2):
                ticket = staff_raise(agent, form, {"count": value})
                task(ticket, quality, agent)
                decide(ticket, supervisor)
    reader = ApprovalReports(supervisor, now=END)
    period = reader.month(MONTH)
    with django_assert_num_queries(6):
        first = reader.tables(period)
    assert first[0].total == 6
    with django_assert_num_queries(6):
        last = reader.tables(period, pages=dict.fromkeys(REPORT_SLUGS, 2))
    assert reader.tables(period, pages=dict.fromkeys(REPORT_SLUGS, 5)) == first
    for start, end in zip(first, last, strict=True):
        assert start.has_next and not start.has_previous
        assert not end.has_next and end.has_previous
        assert start.group_count == end.group_count == 3
        assert [row[0] for row in start.rows] == ["A", "B"]
        assert [row[0] for row in end.rows] == ["C"]
        with django_assert_num_queries(1):
            assert tuple(reader.export(period, start.slug).rows) == start.rows + end.rows
    assert last[-1].rows[0][-2:] == (2, Decimal(3))
