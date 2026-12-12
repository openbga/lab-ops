"""Changes made while an assistant is opening a ticket, and retries at commit."""

from concurrent.futures import Future, ThreadPoolExecutor

import pytest
from django.contrib.auth.models import Group
from django.db import transaction

from assistants.models import ActionReceipt, Activity, DeskAction
from assistants.tests.test_action_tools import BODY, KEY, call, connect
from assistants.tests.test_action_tools import enabled as enabled
from assistants.tests.test_authorization import choice as choice
from assistants.tests.test_ticket_tools import desk as desk
from clients.models import OrganizationType
from core.models import AccessRecord, AuditEvent
from desk.models import RequestEntry, ServiceRequest
from request_forms.models import FieldKind, FieldValue, RequestTemplate, TemplateField
from routing.models import RuleRun
from routing.services import create_rule
from taxonomy import terms
from teams.models import Team, TeamMembership, TeamPolicy
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction
from ticket_tasks.models import Recipe, Task

pytestmark = pytest.mark.django_db
ANSWER = "Loading bay seven"
SUBJECT = "Parcel pickup"
EVENTS = ("request.created", "entry.added", "request_form.filled", "request.task_added")


def overlap(first, client, action, args):
    """Start the call behind a still uncommitted edit or an identical submission."""
    pid = Future()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            original = first()
            worker = pool.submit(on_database_connection, pid, lambda: call(client, action, args))
            assert waits_for_this_transaction(pid.result(5), worker)
        return original, worker.result(10)["result"]


def assert_no_intake():
    assert not ServiceRequest.objects.exists()
    assert not RequestEntry.objects.exists()
    assert not FieldValue.objects.exists()
    assert not Task.objects.exists()
    assert not ActionReceipt.objects.exists()
    assert not AccessRecord.objects.exists()
    assert not AuditEvent.objects.filter(action__in=EVENTS).exists()


def staff_args(desk):
    return {
        "category": desk.category.key,
        "category_terms": terms.drawn([desk.category]),
        "channel": "email",
        "client_id": desk.client.pk,
        "subject": SUBJECT,
        "body": BODY,
        "idempotency_key": KEY,
    }


@pytest.mark.django_db(transaction=True)
def test_category_terms_checked_after_waiting_for_new_priority(desk, choice, enabled):
    client = connect(choice, enabled, desk.staff, DeskAction.LOG)

    def edit():
        desk.category.default_priority = "high"
        desk.category.save(update_fields=["default_priority"])

    _, result = overlap(edit, client, DeskAction.LOG, staff_args(desk))
    assert result["isError"]
    assert_no_intake()
    assert not call(client, DeskAction.LOG, staff_args(desk))["result"]["isError"]
    assert ServiceRequest.objects.get().priority == "high"


def test_routing_to_an_unreadable_team_undoes_the_whole_call(desk, choice, enabled):
    actor = choice["user"]
    enabled.roles = ["technical"]
    enabled.save()
    TeamPolicy.objects.create(is_enabled=True)
    TeamMembership.objects.create(team=desk.team, user=actor)
    desk.category.default_team = desk.team
    desk.category.save(update_fields=["default_team"])
    desk.staff.groups.add(Group.objects.get_or_create(name="admin")[0])
    destination = Team.objects.create(name="Dispatch", slug="dispatch")
    create_rule(
        actor=desk.staff,
        name="Dispatch parcels",
        reason="Route pickups",
        conditions={"all": []},
        team=destination,
    )
    client = connect(choice, enabled, actor, DeskAction.LOG)
    args = staff_args(desk)
    assert call(client, DeskAction.LOG, args)["result"]["isError"]
    assert_no_intake()
    assert not RuleRun.objects.exists()

    TeamMembership.objects.create(team=destination, user=actor)
    assert not call(client, DeskAction.LOG, args)["result"]["isError"]
    assert ServiceRequest.objects.get().team == destination


@pytest.fixture
def pickup(desk, choice, enabled):
    desk.client.organization_type = OrganizationType.EMPLOYER
    desk.client.save(update_fields=["organization_type"])
    form = RequestTemplate.objects.create(
        name="Pickup",
        key="pickup",
        category=desk.category,
        featured=True,
        organization_types=[OrganizationType.EMPLOYER],
    )
    TemplateField.objects.create(
        template=form, key="where", label="Pickup point", kind=FieldKind.SHORT_TEXT
    )
    Recipe.objects.create(template=form, key="book", title="Book a courier")
    client = connect(choice, enabled, desk.portal, DeskAction.RAISE)
    service = call(client, "portal_get_service", {"service_key": form.key})["result"]
    args = {
        "service_key": form.key,
        "expected_definition": service["structuredContent"]["expected_definition"],
        "answers": {"where": ANSWER},
        "site_id": desk.site.pk,
        "subject": SUBJECT,
        "body": BODY,
        "idempotency_key": KEY,
    }
    return form, client, args


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["organization", "menu", "patient_mark"])
def test_portal_submission_rechecks_the_offer_and_field_after_waiting(desk, pickup, change):
    form, client, args = pickup

    def edit():
        if change == "organization":
            desk.client.organization_type = OrganizationType.OTHER
            desk.client.save(update_fields=["organization_type"])
        elif change == "menu":
            # Menu placement is deliberately outside the signed form definition.
            form.featured = False
            form.save(update_fields=["featured"])
        else:
            RequestTemplate.objects.select_for_update().get(pk=form.pk)
            form.fields.update(holds_patient_information=True)

    _, result = overlap(edit, client, DeskAction.RAISE, args)
    assert result["isError"]
    assert ANSWER not in str(result)
    assert_no_intake()


@pytest.mark.django_db(transaction=True)
def test_overlapping_portal_retries_start_work_once_and_return_the_final_revision(pickup):
    _, client, args = pickup

    def submit():
        return call(client, DeskAction.RAISE, args)["result"]

    original, retry = overlap(submit, client, DeskAction.RAISE, args)
    assert not original["isError"] and retry == original
    ticket = ServiceRequest.objects.get()
    assert FieldValue.objects.get().value == ANSWER
    assert Task.objects.get().ticket == ticket
    assert (
        ticket.revision
        == ActionReceipt.objects.get().revision
        == retry["structuredContent"]["revision"]
    )
    assert ticket.revision > 1
    for action in EVENTS:
        assert AuditEvent.objects.filter(action=action).count() == 1
    assert Activity.objects.filter(operation=DeskAction.RAISE).count() == 2
    assert AccessRecord.objects.filter(ticket_id=ticket.pk).count() == 2
    for model in (ActionReceipt, Activity, AuditEvent, AccessRecord):
        history = str(list(model.objects.values()))
        for value in (ANSWER, SUBJECT, BODY, KEY, args["expected_definition"]):
            assert value not in history


def test_activity_failure_undoes_the_ticket_answers_task_and_receipt(pickup, monkeypatch):
    _, client, args = pickup
    create = Activity.objects.create

    def fail(**kwargs):
        create(**kwargs)
        assert ActionReceipt.objects.exists() and Task.objects.exists()
        raise RuntimeError("History unavailable")

    monkeypatch.setattr(Activity.objects, "create", fail)
    with pytest.raises(RuntimeError, match="History unavailable"):
        call(client, DeskAction.RAISE, args)
    assert_no_intake()
    assert not Activity.objects.filter(operation=DeskAction.RAISE).exists()
