"""Administrators configure future decisions. Trials never raise real tickets."""

# ruff: noqa: F811 - shared ticket form fixtures
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.urls import reverse

from approvals.models import Step
from approvals.setup import save_step
from approvals.setup_summary import plan
from core.models import AuditEvent
from decision_tables import services
from desk.models import ServiceRequest
from region_access.models import RegionPolicy
from request_forms import definition
from request_forms.models import FieldKind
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
    portal_user,
    revision_of,
    staff_category,
    staff_template,
)
from service_levels.models import BusinessCalendar
from teams.models import TeamMembership

pytestmark = pytest.mark.django_db


def save(editor, template, **kwargs):
    return save_step(
        **{
            "actor": editor,
            "template_id": template.pk,
            "key": "review",
            "name": "Review",
            "instructions": "Check the shipping address.",
            "position": 1,
            "expected_revision": revision_of(template),
            "people": [editor],
            **kwargs,
        }
    )


def url(action, obj):
    return reverse(f"approvals:setup-{action}", args=[obj.pk])


def draft(template, user, **kwargs):
    return {
        "name": "Office review",
        "instructions": "Confirm shipping address.",
        "expected_revision": revision_of(template),
        "position": 1,
        "people": [user.pk],
        "group0": "all",
        "counts": "0",
        **kwargs,
    }


def test_order_audit_and_definition(admin, pickup):
    original = definition.token(pickup)
    first = save(admin, pickup)
    assert not definition.unchanged(pickup, original)
    with pytest.raises(ValidationError, match="changed"):
        save(admin, pickup, expected_revision=pickup.revision, key="billing")
    second = save(admin, pickup, key="billing", name="Billing")
    third = save(admin, pickup, key="review-3", position=3)
    with pytest.raises(ValidationError, match="up to three"):
        save(admin, pickup, key="extra")
    with pytest.raises(ValidationError, match="reason"):
        save(admin, pickup, step_id=first.pk)
    with pytest.raises(ValidationError, match="Nothing changed"):
        save(admin, pickup, step_id=first.pk, position=2, reason="No change")
    moved = save(admin, pickup, step_id=first.pk, key="immutable", reason="Move first.")
    assert (moved.key, moved.revision) == ("review", 3)
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["order"] == [second.pk, first.pk, third.pk]
    assert event.after["order"] == [first.pk, second.pk, third.pk]
    assert event.reason == "Move first."
    save(admin, pickup, step_id=first.pk, active=False, reason="Retire.")
    assert list(pickup.approval_steps.filter(active=True).values_list("position", flat=True)) == [
        1,
        2,
    ]
    save(admin, pickup, step_id=first.pk, position=3, reason="Restore.")
    assert revision_of(pickup) == pickup.revision + 6


def test_setup_rejects_invalid_or_unreadable_approvers(
    client, admin, pickup, agent, logistics, portal_user
):
    with pytest.raises(PermissionDenied):
        save(agent, pickup)
    for bad in ([], [portal_user]):
        with pytest.raises(ValidationError):
            save(admin, pickup, people=bad)
    pickup.category.is_restricted = True
    pickup.category.save()
    with pytest.raises(ValidationError):
        save(admin, pickup, people=[agent])
    client.force_login(admin)
    picker = reverse("lookup", args=["approval-staff"])
    params = {"template": pickup.pk, "q": agent.username}
    assert not client.get(picker, params).json()["results"]
    TeamMembership.objects.create(user=agent, team=logistics)
    assert client.get(picker, params).json()["results"][0]["value"] == str(agent.pk)
    step = save(admin, pickup, people=[agent], team=logistics)
    assert not plan(admin, pickup)["rows"][0]["unstaffed"]
    agent.is_active = False
    agent.save()
    assert not client.get(picker, params).json()["results"]
    assert plan(admin, pickup)["rows"][0]["unstaffed"]
    for actor in (portal_user, admin):
        if actor == admin:
            admin.groups.clear()
        client.force_login(actor)
        for address in [url("add", pickup), url("trial", pickup), url("edit", step), picker]:
            assert client.get(address).status_code == 403
        assert client.post(url("add", pickup), draft(pickup, actor)).status_code == 403


def test_directory_scope_rechecked_for_edit_trial_and_summary(client, admin, pickup, clinic):
    test = {"field": "client", "op": "eq", "value": str(clinic.pk)}
    step = save(admin, pickup, conditions={"all": [test]})
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    client.force_login(admin)
    assert client.get(url("edit", step)).status_code == 404
    assert client.get(url("trial", pickup)).status_code == 403
    assert plan(admin, pickup)["rows"][0]["limited"]
    with pytest.raises(PermissionDenied):
        save(admin, pickup, step_id=step.pk, reason="Clear conditions.")
    with pytest.raises(ValidationError):
        save(admin, pickup, conditions={"all": [test]}, key="second")


def test_time_and_cross_form_checks(admin, pickup, staff_template):
    calendar = BusinessCalendar.objects.create(name="Office", hours={"mon": [["09:00", "17:00"]]})
    for answers in (
        {"target_hours": 0},
        {"reminder_hours": -1},
        {"calendar": calendar},
        {"reminder_hours": True},
        {"target_hours": 8761},
    ):
        with pytest.raises(ValidationError):
            save(admin, pickup, **answers)
    for template, sensitive in ((pickup, True), (staff_template, False)):
        field = template.fields.create(
            key="secret", label="Private", kind="number", holds_patient_information=sensitive
        )
        with pytest.raises(ValidationError):
            save(
                admin,
                pickup,
                conditions={"all": [{"field": f"answer.{field.pk}", "op": "gte", "value": "1"}]},
            )
    step = save(admin, pickup, calendar=calendar, target_hours=8, reminder_hours=4)
    assert step.calendar == calendar


def test_basic_editor_limit_and_group_switch(client, admin, pickup):
    client.force_login(admin)
    endpoint = url("add", pickup)
    page = client.get(endpoint)
    assert b"Use rule conditions" in page.content
    data = draft(pickup, admin, counts="4")
    for index in range(4):
        for key, value in {
            "field": "priority",
            "previous": "priority",
            "op": "eq",
            "value": "high",
        }.items():
            data[f"t0_{index}_{key}"] = value
    response = client.post(endpoint, data)
    assert b"up to three conditions" in response.content
    changed = client.post(endpoint, {**data, "adjust": "advanced"})
    assert b"Add group" in changed.content
    data.update(
        advanced="True",
        counts="1,1",
        group1="any",
        t1_0_field="channel",
        t1_0_previous="channel",
        t1_0_op="eq",
        t1_0_value="phone",
    )
    assert client.post(endpoint, data).status_code == 302
    step = pickup.approval_steps.get()
    assert step.conditions["all"][1]["any"][0]["value"] == "phone"
    assert b"Match within group" in client.get(url("edit", step)).content


def test_trial_matches_exact_decimals_catalog_and_confirmation(client, admin, pickup, catalog):
    client.force_login(admin)
    field = pickup.fields.create(label="Accepted", key="accepted", kind=FieldKind.CONFIRMATION)
    number = f"answer.{pickup.fields.get(key='count').pk}"
    items = f"answer.{pickup.fields.get(key='items').pk}"
    confirm = f"answer.{field.pk}"
    item_id = str(catalog.items.get(code="TEST-BAG").pk)
    conditions = {
        "all": [
            {"field": number, "op": "gte", "value": "4.0001"},
            {"field": items, "op": "in", "value": [item_id]},
            {"field": confirm, "op": "eq", "value": "yes"},
        ]
    }
    save(admin, pickup, conditions=conditions)
    save(admin, pickup, key="second", position=2)
    Step.objects.create(template=pickup, name="Preset", key="preset", position=3, preset=True)
    before = AuditEvent.objects.count()
    data = {"expected_revision": revision_of(pickup), items: [item_id], confirm: "yes", number: "4"}
    page = client.post(url("trial", pickup), data)
    assert b"Conditions did not match" in page.content and b"Dormant" in page.content
    assert b"Patient identifier" not in page.content and b"Courier" not in page.content
    assert [row["result"] for row in page.context["results"]] == [
        "Not needed",
        "Ask first",
        "Dormant",
    ]
    assert "no-store" in page["Cache-Control"]
    data[number] = "4.0001"
    page = client.post(url("trial", pickup), data)
    assert [row["result"] for row in page.context["results"]] == [
        "Ask first",
        "Ask after earlier approvals",
        "Dormant",
    ]
    assert b"Number of coolers is at least 4.0001" in page.content
    assert not ServiceRequest.objects.exists()
    assert before == AuditEvent.objects.count()


def test_trial_uses_published_version_and_reports_unstaffed_row(client, admin, agent, pickup):
    config = {
        "actor": admin,
        "template": pickup,
        "name": "Office",
        "purpose": "approvers",
        "content": f"priority,approvers\nhigh,{agent.pk}\n".encode(),
    }
    preview = services.preview_import(**config)
    table = services.import_table(
        **config, expected_version=0, digest=preview.digest, reason="Select the supervisor."
    ).table
    with pytest.raises(ValidationError):
        save(admin, pickup, table=table)
    save(admin, pickup, table=table, people=[])
    client.force_login(admin)
    endpoint = url("trial", pickup)
    low = {"expected_revision": revision_of(pickup), "priority": "normal"}
    assert b"No matching row" in client.post(endpoint, low).content
    high = {**low, "priority": "high"}
    page = client.post(endpoint, high)
    assert b"Row 2" in page.content and agent.username.encode() in page.content
    agent.is_active = False
    agent.save()
    assert plan(admin, pickup)["rows"][0]["unstaffed"]
    assert b"No eligible approver" in client.post(endpoint, high).content


@pytest.mark.django_db(transaction=True)
def test_concurrent_edits_publish_one_complete_plan(admin, pickup):
    barrier = Barrier(2)

    def create(key):
        try:
            barrier.wait(timeout=10)
            save(admin, pickup, key=key, expected_revision=pickup.revision)
        except ValidationError as exc:
            assert "changed" in str(exc)
            return False
        finally:
            connections.close_all()
        return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(create, ["a", "b"])) == [False, True]
    assert pickup.approval_steps.count() == 1
    assert AuditEvent.objects.filter(action="approval_step.created").count() == 1


def test_dormant_preset_and_stale_editor(client, admin, pickup):
    step = Step.objects.create(
        template=pickup,
        preset=True,
        name="Office review",
        key="office",
        position=1,
        instructions="Confirm the address.",
    )
    client.force_login(admin)
    detail = reverse("request_forms:template-detail", args=[pickup.pk])
    assert b"Dormant" in client.get(detail).content
    data = draft(pickup, admin, active="on", reason="Assign the named reviewers.")
    assert client.post(url("edit", step), data).status_code == 302
    assert b"Dormant" not in client.get(detail).content
    stale = client.post(url("edit", step), {**data, "name": "Another title"})
    assert b"Reload and review" in stale.content and b"Another title" in stale.content
    assert b"Reload and review" in client.post(url("trial", pickup), data).content
    step.refresh_from_db()
    assert step.name == "Office review" and step.people.get() == admin


def test_remote_choices_search_and_paging(client, admin, agent, pickup, monkeypatch):
    from dataclasses import replace

    from core.lookups import LOOKUPS

    client.force_login(admin)
    lookup = "approval-staff"
    monkeypatch.setitem(LOOKUPS, lookup, replace(LOOKUPS[lookup], page_size=1))
    picker = reverse("lookup", args=[lookup])
    params = {"template": pickup.pk, "q": "forms"}
    first = client.get(picker, params).json()
    second = client.get(picker, {**params, "page": 2}).json()
    assert first["more"] and not second["more"]
    assert [result["value"] for result in first["results"] + second["results"]] == [
        str(admin.pk),
        str(agent.pk),
    ]
    assert client.get(picker).status_code == 404
