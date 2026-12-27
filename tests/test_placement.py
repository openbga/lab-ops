"""The regional editor, sample and live ticket routes share one decision history."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction

from core.models import AuditEvent
from desk.models import Status
from desk.services import change_status
from desk.tests.test_contract import new_request
from request_forms.models import FieldKind, RequestTemplate
from request_forms.tests.test_values import portal_raise, staff_raise
from routing import engine, placement, placement_import, services
from routing.models import Event, Outcome, Rule, RuleRevision, RuleRun
from service_levels.models import ServiceTarget
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db

REASON = "Assign the regional intake desk."


@pytest.fixture
def category():
    parent = RequestCategory.objects.create(key="logistics", name="Logistics")
    return RequestCategory.objects.create(
        key="pickup", name="Pickup", parent=parent, client_may_raise=True
    )


@pytest.fixture
def choice(category):
    form = RequestTemplate.objects.create(name="Pickup", key="pickup", category=category)
    return form.fields.create(
        key="service", label="Service", kind=FieldKind.CHOICE, choices=["Courier", "Counter"]
    )


def definition(network, name, team, **conditions):
    return placement.Definition(name=name, team=str(network.teams[team].pk), **conditions)


def submit(network, name, team, **conditions):
    return placement.save(
        actor=network.admin, reason=REASON, definition=definition(network, name, team, **conditions)
    )


def general(network, team, **overrides):
    return services.create_rule(
        actor=network.admin,
        name="Default routing",
        team=network.teams[team],
        reason=REASON,
        conditions={"all": []},
        **overrides,
    )


def test_order_and_distinct_fallback_lists(regional_network, category):
    n = regional_network
    ordinary = general(n, "SOUTH")
    by_group = submit(n, "Group", "NORTH", group=str(category.parent_id))
    by_region = submit(n, "Region", "CENTRAL", region=str(n.regions["NORTH"].pk))
    by_category = submit(n, "Category", "MAIN", category=str(category.pk))
    by_country = submit(n, "Country", "SOUTH", country="CA")
    assert list(placement.rules()) == [by_country, by_region, by_category, by_group]
    assert list(placement.rules().values_list("position", flat=True)) == [1, 2, 3, 4]
    for country, winner in [("CA", by_country), ("US", by_region), ("DE", by_category)]:
        options = dict(actor=n.admin, category=str(category.pk), country=country)
        trial = placement.trial(**options)
        assert trial.team == winner.current.team
        assert trial.steps[-1].revision == winner.current
        assert len(trial.steps) == placement.rules().get(pk=winner.pk).position
    assert not RuleRun.objects.exists()
    other = RequestCategory.objects.create(
        key="local",
        name="Local",
        parent=RequestCategory.objects.create(key="other", name="Other"),
        default_team=n.teams["CENTRAL"],
    )
    assert new_request(n.admin, other).team == ordinary.current.team
    services.retire_rule(actor=n.admin, rule=ordinary, expected_revision=1, reason=REASON)
    assert new_request(n.admin, other).team == n.teams["CENTRAL"]
    assert list(placement.rules().values_list("position", flat=True)) == [1, 2, 3, 4]


def test_rule_prefers_answer_and_history_keeps_the_placement(
    regional_network, choice, client_org, portal_user
):
    n = regional_network
    field = f"answer.{choice.pk}"
    submit(n, "Canadian desk", "NORTH", country="CA")
    rule = submit(n, "Counter pickup", "CENTRAL", country="CA", field=field, answer="Counter")
    original = rule.current
    target = ServiceTarget.objects.create(
        name="Central promise",
        laboratory=n.laboratories["CENTRAL"],
        resolution_minutes=360,
        first_response_minutes=45,
    )
    trial = placement.trial(
        actor=n.admin,
        category=str(choice.template.category_id),
        country="CA",
        field=field,
        answer="Counter",
    )
    assert trial.steps[0].revision == original
    client_org.country = "CA"
    client_org.save()
    customer = portal_user(client_org)
    values = {"service": "Counter"}
    ticket = portal_raise(customer, choice.template, values)
    ticket.refresh_from_db()
    assert ticket.team == trial.team == n.teams["CENTRAL"]
    assert ticket.laboratory == n.laboratories["CENTRAL"]
    assert ticket.country == "CA" and ticket.region == n.regions["NORTH"]
    assert ticket.clock.target == target
    assert not ticket.entries.filter(event_action="laboratory_transferred").exists()
    assert staff_raise(n.admin, choice.template, values, country="CA").team == trial.team
    assert staff_raise(n.admin, choice.template, {}, country="CA").team == n.teams["NORTH"]
    placement.save(
        actor=n.admin,
        rule=rule,
        expected_revision=1,
        reason=REASON,
        definition=definition(
            n, "Counter elsewhere", "SOUTH", country="CA", field=field, answer="Counter"
        ),
    )
    assert ticket.rule_runs.get().revision == original
    assert (
        ticket.entries.get(event_action="rule_applied").event_data["rule_revision_id"]
        == original.pk
    )
    assert portal_raise(customer, choice.template, values).team == n.teams["SOUTH"]


def test_warnings_can_be_jointly_unreachable_and_become_available(regional_network, category):
    n = regional_network
    region = submit(n, "Northern", "MAIN", region=str(n.regions["NORTH"].pk))
    ca = submit(n, "Canadian", "CENTRAL", country="CA")
    submit(n, "US", "SOUTH", country="US")
    choices = placement.directory(n.admin)
    assert "Earlier" in placement.warnings(placement.rules(), choices)[region.pk]
    Team.objects.filter(pk=n.teams["CENTRAL"].pk).update(is_active=False)
    warnings = placement.warnings(placement.rules(), placement.directory(n.admin))
    assert region.pk not in warnings
    assert "Inactive" in warnings[ca.pk]
    ticket = new_request(n.admin, category, country="CA")
    assert ticket.team == n.teams["MAIN"]
    assert list(ticket.rule_runs.order_by("pk").values_list("outcome", flat=True)) == [
        Outcome.INACTIVE,
        Outcome.UNMATCHED,
        Outcome.APPLIED,
    ]


def test_ordinary_editor_cannot_replace_the_computed_order(regional_network, category):
    n = regional_network
    rule = submit(n, "Exceptions", "SOUTH", country="CA")
    with pytest.raises(ValidationError):
        services.retire_rule(actor=n.admin, rule=rule, reason=REASON, expected_revision=1)
    with pytest.raises(ValidationError, match="already tests"):
        submit(n, "Shadow", "NORTH", country="CA")
    with pytest.raises(ValidationError):
        placement.retire(actor=n.admin, rule=rule, expected_revision=9, reason=REASON)
    with pytest.raises(DatabaseError, match="ordering policy"), transaction.atomic():
        Rule.objects.filter(pk=rule.pk).update(placement=False)
    with pytest.raises(DatabaseError, match="chosen team"), transaction.atomic():
        RuleRevision.objects.create(
            rule=rule,
            number=2,
            actor=n.admin,
            position=1,
            name="Broken",
            operation="changed",
            reason=REASON,
            event=Event.CLIENT_REPLY,
            conditions={"all": []},
        )
    assert RuleRevision.objects.count() == 1
    placement.retire(actor=n.admin, rule=rule, reason=REASON, expected_revision=1)
    submit(n, "Replacement", "NORTH", country="CA")
    assert new_request(n.admin, category, country="CA").team == n.teams["NORTH"]


def test_only_active_compatible_nonpatient_choices(regional_network, category, choice):
    n = regional_network
    field = f"answer.{choice.pk}"
    row = definition(n, "Collections", "SOUTH", field=field, answer="Courier")
    other = RequestCategory.objects.create(key="collect", name="Collection", parent=category.parent)
    for invalid in [
        replace(row, category=str(other.pk)),
        replace(row, country="CA", region=str(n.regions["NORTH"].pk)),
        replace(row, category=str(category.pk), group=str(category.parent_id)),
        replace(row, field="client_state", answer="WA"),
        replace(row, answer=""),
        replace(row, answer="Other"),
        replace(row, team=""),
    ]:
        with pytest.raises(ValidationError):
            placement.save(actor=n.admin, definition=invalid, reason=REASON)
    published = placement.save(actor=n.admin, definition=row, reason=REASON)
    choice.holds_patient_information = True
    choice.save()
    choices = placement.directory(n.admin)
    assert field not in choices.catalog
    assert "Unreachable" in placement.warnings(placement.rules(), choices)[published.pk]
    with pytest.raises(ValidationError):
        placement.trial(actor=n.admin, category=str(category.pk), field=field, answer="Courier")


def test_later_rule_cannot_transfer_or_stop_a_following_rule(regional_network, category):
    n = regional_network
    ticket = new_request(n.admin, category, country="CA")
    general(n, "SOUTH", event=Event.STATUS, stop=True, note="Should not be added")
    services.create_rule(
        actor=n.admin,
        name="Alert",
        reason=REASON,
        event=Event.STATUS,
        priority="high",
        conditions={"all": []},
    )
    change_status(
        actor=n.admin, request=ticket, expected_revision=1, status=Status.WAITING_THIRD_PARTY
    )
    ticket.refresh_from_db()
    assert ticket.priority == "high" and ticket.team == n.teams["MAIN"]
    assert not ticket.entries.filter(body="Should not be added").exists()
    assert list(ticket.rule_runs.order_by("pk").values_list("outcome", flat=True)) == [
        Outcome.REVIEW,
        Outcome.APPLIED,
    ]


def test_publication_uses_a_preview_bound_to_actor_and_whole_list(regional_network, choice, staff):
    n = regional_network
    team = n.teams["SOUTH"]
    upload = (
        f"name,team,country,region,category,group,field,answer\r\n"
        f'"Courier, Canadian",{team.slug},Canada,,pickup,,pickup.service,Courier\r\n'
        f"Rest of region,{team.slug},,North,,logistics,,\r\n"
    ).encode("utf-8-sig")
    preview = placement_import.preview(actor=n.admin, content=upload)
    assert not Rule.objects.exists()
    assert [(row.line, row.team) for row in preview.rows] == [(2, team), (3, team)]
    assert "Courier" in preview.rows[0].criteria
    params = dict(actor=n.admin, content=upload, digest=preview.digest, reason=REASON)
    with pytest.raises(PermissionDenied):
        placement_import.publish(**{**params, "actor": staff("desk", "supervisor")})
    with pytest.raises(ValidationError, match="Preview"):
        placement_import.publish(**{**params, "actor": staff("another", "admin")})
    submit(n, "New exception", "MAIN", country="FR")
    with pytest.raises(ValidationError, match="Preview"):
        placement_import.publish(**params)
    assert Rule.objects.count() == 1
    params["digest"] = placement_import.preview(actor=n.admin, content=upload).digest
    Team.objects.filter(pk=team.pk).update(name="Changed destination")
    with pytest.raises(ValidationError, match="Preview"):
        placement_import.publish(**params)
    params["digest"] = placement_import.preview(actor=n.admin, content=upload).digest
    assert placement_import.publish(**params) == 2
    assert Rule.objects.count() == RuleRevision.objects.count() == 3
    assert AuditEvent.objects.filter(action="ticket_rule.created").count() == 3
    with pytest.raises(ValidationError, match="already tests"):
        placement_import.publish(**params)


def test_preview_reports_each_bad_line_without_writing_or_echoing_content(
    regional_network, category
):
    n = regional_network
    slug = n.teams["NORTH"].slug
    content = (
        f"name,team,country\nStandard,{slug},CA\nOther,{slug},Canada\n"
        f"Private,PRIVATE-UNKNOWN,\nIncomplete,{slug},XX\n"
    ).encode()
    with pytest.raises(ValidationError) as exc:
        placement_import.preview(actor=n.admin, content=content)
    assert all(f"Line {i}." in str(exc.value) for i in (3, 4, 5))
    assert "PRIVATE-UNKNOWN" not in str(exc.value)
    assert not Rule.objects.exists()


def test_destination_is_rechecked_after_a_team_change(regional_network, category, monkeypatch):
    n = regional_network
    submit(n, "Local", "SOUTH")
    hold = engine._hold_destinations

    def race(steps):
        Team.objects.filter(pk=n.teams["SOUTH"].pk).update(laboratory=n.laboratories["NORTH"])
        return hold(steps)

    monkeypatch.setattr(engine, "_hold_destinations", race)
    with pytest.raises(engine.Busy):
        new_request(n.admin, category)
    assert not RuleRun.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()


@pytest.mark.django_db(transaction=True)
def test_duplicate_placement_race_is_decided_once(regional_network):
    n = regional_network
    ready = Barrier(2, timeout=20)

    def attempt(code):
        try:
            ready.wait()
            submit(n, code, code, country="FR")
            return True
        except ValidationError as exc:
            assert "already tests" in str(exc)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(attempt, ["NORTH", "SOUTH"])) == [False, True]
    assert Rule.objects.count() == 1


def test_secondary_trigger_cannot_reuse_intake_transfer_permission(regional_network, category):
    n = regional_network
    ticket = new_request(n.admin, category, country="CA")
    general(n, "SOUTH", triggers=[{"event": "created"}, {"event": "status"}])
    change_status(
        actor=n.admin, request=ticket, expected_revision=1, status=Status.WAITING_THIRD_PARTY
    )
    ticket.refresh_from_db()
    run = ticket.rule_runs.get()
    assert (run.event, run.outcome) == (Event.STATUS, Outcome.REVIEW)
    assert ticket.team == n.teams["MAIN"]
