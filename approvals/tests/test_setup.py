"""Administrators configure future decisions. Trials never raise real tickets."""

# ruff: noqa: F811 - shared ticket form fixtures
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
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
from request_forms.models import Audience, FieldKind
from request_forms.services import update_field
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
from service_levels.services import update_calendar
from teams.models import TeamMembership

pytestmark = pytest.mark.django_db

SIGNATURE_INDICATOR = b'<div class="vr-muted">Signature required</div>'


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


def test_signature_requirement_is_attributed_and_staff_only(admin, pickup):
    step = save(admin, pickup)
    assert not step.require_signature

    with pytest.raises(ValidationError) as invalid:
        save(admin, pickup, key="bad-type", require_signature="yes")
    assert "require_signature" in invalid.value.message_dict
    with pytest.raises(ValidationError) as conflict:
        save(admin, pickup, key="client", people=[], client_approval=True, require_signature=True)
    assert conflict.value.message_dict == {
        "require_signature": ["Only staff approval steps can require a signature."]
    }
    assert pickup.approval_steps.count() == 1
    assert revision_of(pickup) == pickup.revision + 1
    assert not AuditEvent.objects.filter(action="approval_step.updated").exists()

    signed = save(
        admin, pickup, step_id=step.pk, require_signature=True, reason="Sign shipping review."
    )
    assert signed.require_signature and signed.revision == step.revision + 1
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["step"]["require_signature"] is False
    assert event.after["step"]["require_signature"] is True
    assert event.reason == "Sign shipping review."

    unsigned = save(admin, pickup, step_id=step.pk, reason="Restore the unsigned step.")
    assert not unsigned.require_signature and unsigned.revision == signed.revision + 1
    signed.refresh_from_db()
    assert not signed.require_signature


def test_signature_setting_survives_a_conflicting_client_submission(client, admin, pickup):
    client.force_login(admin)
    data = draft(pickup, admin, people=[], client_approval="on", require_signature="on", margin="0")
    response = client.post(url("add", pickup), data)
    form = response.context["form"]
    assert "require_signature" in form.errors
    assert form["client_approval"].value() and form["require_signature"].value()
    assert form["name"].value() == "Office review" and form["margin"].value() == "0"
    assert not pickup.approval_steps.exists()

    data.update(client_approval="", people=[admin.pk], margin="")
    assert client.post(url("add", pickup), data).status_code == 302
    step = pickup.approval_steps.get()
    assert step.require_signature
    form = client.get(url("edit", step)).context["form"]
    assert form["require_signature"].value() is True
    detail = reverse("request_forms:template-detail", args=[pickup.pk])
    assert SIGNATURE_INDICATOR in client.get(detail).content
    trial = client.post(url("trial", pickup), {"expected_revision": revision_of(pickup)})
    assert b"Ask first" in trial.content and SIGNATURE_INDICATOR in trial.content
    assert not ServiceRequest.objects.exists()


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


def test_compact_approvers_survive_refresh_and_save(client, admin, pickup, agent):
    step = save(admin, pickup)
    client.force_login(admin)
    path = url("edit", step)
    ids = [str(admin.pk), str(agent.pk)]
    data = draft(pickup, admin, people=json.dumps(ids), active="on", reason="Add another reviewer.")

    refreshed = client.post(path, {**data, "adjust": "advanced"})
    assert refreshed.context["form"]["people"].value() == ids
    invalid = client.post(path, {**data, "reason": ""})
    assert invalid.context["form"].errors.keys() == {"reason"}
    assert invalid.context["form"]["people"].value() == ids
    assert client.post(path, data).status_code == 302
    assert set(step.people.all()) == {admin, agent}
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["step"]["people"] == [admin.pk]
    assert event.after["step"]["people"] == sorted([admin.pk, agent.pk])
    assert event.reason == data["reason"]
    assert b"Reload and review" in client.post(path, data).content


def test_compact_approvers_reject_ambiguous_or_ineligible_lists(client, admin, pickup, portal_user):
    client.force_login(admin)
    endpoint = url("add", pickup)
    data = draft(pickup, admin, people=[])
    packed = json.dumps([str(admin.pk)])
    for invalid in ("[", "[]", [packed, packed], [packed, admin.pk], [admin.pk, packed]):
        assert client.post(endpoint, {**data, "people": invalid}).status_code == 400

    for unavailable in ([str(portal_user.pk)], ["unavailable"], [str(i) for i in range(1, 1002)]):
        values = json.dumps([str(admin.pk), *unavailable])
        form = client.post(endpoint, {**data, "people": values}).context["form"]
        assert "Remove unavailable approvers" in form.errors["people"][0]
        assert "Unavailable approvers" in str(form["people"])
        assert portal_user.username not in str(form["people"])
    assert not pickup.approval_steps.exists()
    assert not AuditEvent.objects.filter(action="approval_step.created").exists()


def test_unavailable_approvers_need_review_before_saving(client, admin, pickup, agent, logistics):
    TeamMembership.objects.create(user=agent, team=logistics)
    step = save(admin, pickup, people=[admin, agent], team=logistics)
    client.force_login(admin)
    path = url("edit", step)
    data = draft(
        pickup, admin, people=[admin.pk, agent.pk], team=logistics.pk, active="on", reason="Rename."
    )
    agent.is_active = False
    agent.save(update_fields=["is_active"])

    # The only team member became unavailable before opening the step or mid-edit.
    for page in (
        client.get(path),
        client.post(path, {**data, "adjust": "advanced"}),
        client.post(path, data),
    ):
        form = page.context["form"]
        people, team = str(form["people"]), str(form["team"])
        assert "Unavailable approvers" in people and admin.username in people
        assert agent.username not in people and f'value="{agent.pk}"' not in people
        assert "Unavailable team" in team and logistics.name not in team

    data.update(people=[admin.pk, "unavailable"], team="unavailable")
    refused = client.post(path, data).context["form"]
    assert "Remove unavailable approvers" in refused.errors["people"][0]
    assert "Choose another team" in refused.errors["team"][0]
    assert not AuditEvent.objects.filter(action="approval_step.updated").exists()
    assert revision_of(pickup) == data["expected_revision"]
    step.refresh_from_db()
    assert step.team == logistics and set(step.people.all()) == {admin, agent}

    data = draft(pickup, admin, active="on", reason="Remove the former approvers.")
    response = client.post(path, data)
    assert response.status_code == 200
    refused = response.context["form"]
    assert "Choose another team" in refused.errors["team"][0]
    assert "Unavailable team" in str(refused["team"])
    assert revision_of(pickup) == data["expected_revision"]
    assert not AuditEvent.objects.filter(action="approval_step.updated").exists()

    data["team"] = ""
    assert client.post(path, data).status_code == 302
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["step"]["team"] == logistics.pk
    assert event.before["step"]["people"] == sorted([admin.pk, agent.pk])
    assert event.after["step"]["team"] is None
    assert event.after["step"]["people"] == [admin.pk]
    assert event.reason == data["reason"]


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


def test_omitted_timing_survives_refresh_and_save_until_cleared(client, admin, pickup):
    calendar = BusinessCalendar.objects.create(name="Office", hours={"mon": [["09:00", "17:00"]]})
    step = save(admin, pickup, calendar=calendar, target_hours=8, reminder_hours=4)
    client.force_login(admin)
    path = url("edit", step)
    data = draft(pickup, admin, active="on")
    timing = {"target_hours": 8, "calendar": calendar.pk, "reminder_hours": 4}
    for page in (client.post(path, {**data, "adjust": "advanced"}), client.post(path, data)):
        form = page.context["form"]
        for name, value in timing.items():
            assert form[name].value() == str(value)
    assert revision_of(pickup) == data["expected_revision"]

    data["reason"] = "Rename review."
    assert client.post(path, data).status_code == 302
    step.refresh_from_db()
    assert step.name == data["name"] and step.calendar == calendar
    assert step.target_hours == 8 and step.reminder_hours == 4

    data.update(expected_revision=revision_of(pickup), reason="Remove timing.", target_hours="")
    assert "target_hours" in client.post(path, data).context["form"].errors
    assert client.post(path, {**data, "calendar": "", "reminder_hours": ""}).status_code == 302
    step.refresh_from_db()
    assert step.target_hours is None and step.calendar is None and step.reminder_hours is None
    event = AuditEvent.objects.get(
        action="approval_step.updated", actor=admin, reason=data["reason"]
    )
    for name, value in timing.items():
        assert event.before["step"][name] == value
        assert event.after["step"][name] is None


@pytest.mark.parametrize("replace", [True, False])
def test_restoring_step_requires_review_of_inactive_calendar(client, admin, pickup, replace):
    hours = {"mon": [["09:00", "17:00"]]}
    calendar = BusinessCalendar.objects.create(name="Office", hours=hours)
    step = save(admin, pickup, calendar=calendar, target_hours=8)
    save(
        admin,
        pickup,
        step_id=step.pk,
        calendar=calendar,
        target_hours=8,
        active=False,
        reason="Pause reviews.",
    )
    client.force_login(admin)
    path = url("edit", step)
    data = draft(pickup, admin, active="on", reason="Resume reviews.", target_hours=8)
    update_calendar(
        actor=admin,
        calendar_id=calendar.pk,
        expected_revision=calendar.revision,
        is_active=False,
        reason="Office closed.",
    )

    # A calendar can be retired before opening the form or while editing it.
    for page in (
        client.get(path),
        client.post(path, {**data, "calendar": calendar.pk, "adjust": "advanced"}),
        client.post(path, {**data, "calendar": calendar.pk}),
        client.post(path, data),
    ):
        assert page.status_code == 200
        field = str(page.context["form"]["calendar"])
        assert 'value="unavailable" selected' in field and "Unavailable calendar" in field

    data["calendar"] = "unavailable"
    refused = client.post(path, data).context["form"]
    assert "Choose an active calendar" in refused.errors["calendar"][0]
    assert revision_of(pickup) == data["expected_revision"]
    step.refresh_from_db()
    assert not step.active and step.calendar == calendar
    assert AuditEvent.objects.filter(action="approval_step.updated").count() == 1

    replacement = BusinessCalendar.objects.create(name="Dispatch", hours=hours) if replace else None
    data["calendar"] = replacement.pk if replacement else ""
    assert client.post(path, data).status_code == 302
    step.refresh_from_db()
    assert step.active and step.calendar == replacement and step.target_hours == 8
    event = AuditEvent.objects.get(
        action="approval_step.updated", actor=admin, reason=data["reason"]
    )
    assert event.before["step"]["calendar"] == calendar.pk
    assert event.after["step"]["calendar"] == step.calendar_id


def test_client_approval_setup_and_trial(client, admin, pickup):
    first = save(admin, pickup, key="staff-check")
    preset = Step.objects.create(
        template=pickup, name="Pickup count", key="quantity", position=2, preset=True
    )
    amount = pickup.fields.get(key="count")
    private = pickup.fields.create(
        key="internal-count", label="Internal count", kind=FieldKind.NUMBER, audience=Audience.STAFF
    )
    client.force_login(admin)
    endpoint = url("edit", preset)
    data = draft(
        pickup,
        admin,
        name="Confirm pickup quantity",
        instructions="Tell us if the number of coolers is correct.",
        position=2,
        people=[],
        client_approval="on",
        amount_field=private.pk,
        margin="0.1250",
        active="on",
        reason="Ask the client.",
        counts="1",
        t0_0_field="priority",
        t0_0_previous="priority",
        t0_0_op="eq",
        t0_0_value="high",
    )
    response = client.post(endpoint, data)
    form = response.context["form"]
    assert "amount_field" in form.errors
    assert "Client organization" in response.content.decode()
    assert list(form.fields["amount_field"].queryset) == [amount]
    data["amount_field"] = amount.pk
    assert client.post(endpoint, data).status_code == 302
    preset.refresh_from_db()
    assert preset.client_approval and not preset.people.exists()
    assert preset.amount_field == amount and preset.margin == Decimal("0.1250")
    event = AuditEvent.objects.get(action="approval_step.updated")
    assert event.after["step"]["margin"] == "0.1250"
    assert event.before["step"]["client_approval"] is False
    assert event.after["step"]["amount_field"] == amount.pk
    assert event.after["order"] == [first.pk, preset.pk]
    assert event.reason == "Ask the client."
    context = plan(admin, pickup)
    assert not context["rows"][1]["dormant"]
    trial_data = {"expected_revision": revision_of(pickup), "priority": "high"}
    high = client.post(url("trial", pickup), trial_data)
    assert b"Client steps assume a ticket for a client organization." in high.content
    assert [row["result"] for row in high.context["results"]] == [
        "Ask first",
        "Ask after earlier approvals",
    ]
    assert high.context["results"][1]["labels"] == "Client organization"
    low = client.post(url("trial", pickup), {**trial_data, "priority": "normal"})
    assert low.context["results"][1]["result"] == "Not needed"
    assert not ServiceRequest.objects.exists()


def test_client_approval_validates_source_and_amount_in_service(
    admin, agent, logistics, pickup, staff_template
):
    amount = pickup.fields.get(key="count")
    amount_in_other_form = staff_template.fields.create(
        key="estimate", label="Estimate", kind=FieldKind.NUMBER, audience=Audience.SHOWN
    )
    patient = pickup.fields.create(
        key="age", label="Age", kind=FieldKind.NUMBER, holds_patient_information=True
    )
    inactive = pickup.fields.create(
        key="retired-count", label="Retired count", kind=FieldKind.NUMBER, is_active=False
    )
    client_source = {"client_approval": True, "people": []}
    with pytest.raises(PermissionDenied):
        save(agent, pickup, **client_source)
    for field in (amount_in_other_form, patient, inactive, pickup.fields.get(key="ready-at")):
        with pytest.raises(ValidationError) as exc:
            save(admin, pickup, **client_source, amount_field=field)
        assert "amount_field" in exc.value.message_dict
    for margin in ("-0.0001", "0.00001", "10000000000.0000", "NaN"):
        with pytest.raises(ValidationError) as exc:
            save(admin, pickup, **client_source, amount_field=amount, margin=Decimal(margin))
        assert "margin" in exc.value.message_dict
    with pytest.raises(ValidationError, match="amount field"):
        save(admin, pickup, **client_source, margin=Decimal(0))
    with pytest.raises(ValidationError, match="Clear the named staff"):
        save(admin, pickup, client_approval=True)
    with pytest.raises(ValidationError, match="Clear the named staff"):
        save(admin, pickup, **client_source, team=logistics)
    with pytest.raises(ValidationError, match="Select client approval"):
        save(admin, pickup, amount_field=amount)
    step = save(admin, staff_template, **client_source, amount_field=amount_in_other_form)
    assert step.client_approval and step.margin is None
    pickup.category.is_restricted = True
    pickup.category.save()
    step = save(admin, pickup, **client_source, amount_field=amount, margin=Decimal(0))
    assert step.margin == Decimal(0)


def test_client_approval_unavailable_for_privacy(client, admin, pickup):
    pickup.category.preset = "privacy"
    pickup.category.save()
    client.force_login(admin)
    page = client.get(url("add", pickup))
    assert "client_approval" not in page.context["form"].fields
    assert b"Privacy tickets can use staff approvers only." in page.content
    with pytest.raises(ValidationError, match="Privacy tickets"):
        save(admin, pickup, client_approval=True, people=[])


def test_client_approval_amount_field_definition_stays_valid(admin, pickup):
    amount = pickup.fields.get(key="count")
    config = {
        "client_approval": True,
        "people": [],
        "amount_field": amount,
        "margin": Decimal(0),
    }
    step = save(admin, pickup, **config)
    field_edit = {"actor": admin, "field_id": amount.pk, "reason": "Correct the field."}
    for changes in (
        {"is_active": False},
        {"kind": FieldKind.SHORT_TEXT},
        {"audience": Audience.STAFF},
        {"holds_patient_information": True},
    ):
        with pytest.raises(ValidationError) as exc:
            update_field(**field_edit, expected_revision=amount.revision, **changes)
        assert exc.value.message_dict.keys() == changes.keys()
    amount = update_field(
        **field_edit,
        expected_revision=amount.revision,
        audience=Audience.SHOWN,
        label="Coolers requested",
    )
    save(admin, pickup, **config, step_id=step.pk, active=False, reason="Retire the step.")
    amount = update_field(
        **field_edit, expected_revision=amount.revision, holds_patient_information=True
    )
    assert amount.holds_patient_information
    with pytest.raises(ValidationError, match="visible to clients"):
        save(admin, pickup, **config, step_id=step.pk, reason="Restore the step.")


@pytest.mark.parametrize("margin", [None, Decimal("0.0000"), Decimal("0.1250")])
def test_omitted_amount_keeps_the_saved_field_and_margin(client, admin, pickup, margin):
    amount = pickup.fields.get(key="count")
    step = save(admin, pickup, people=[], client_approval=True, amount_field=amount, margin=margin)
    client.force_login(admin)
    path = url("edit", step)
    data = draft(
        pickup, admin, people=[], client_approval="on", active="on", reason="Rename review."
    )
    assert client.post(path, data).status_code == 302
    step.refresh_from_db()
    assert step.name == data["name"] and step.amount_field == amount
    assert step.margin == margin
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.after["step"]["margin"] == event.before["step"]["margin"]


def test_omitted_margin_survives_refresh_until_explicitly_cleared(client, admin, pickup):
    amount = pickup.fields.get(key="count")
    step = save(
        admin, pickup, people=[], client_approval=True, amount_field=amount, margin=Decimal("0")
    )
    client.force_login(admin)
    path = url("edit", step)
    data = draft(
        pickup, admin, people=[], client_approval="on", active="on", amount_field=amount.pk
    )
    for page in (client.post(path, {**data, "adjust": "advanced"}), client.post(path, data)):
        assert page.context["form"]["margin"].value() == "0.0000"
    assert revision_of(pickup) == data["expected_revision"]

    data["reason"] = "Stop asking again on increases."
    refused = client.post(path, {**data, "amount_field": ""})
    assert "margin" in refused.context["form"].errors
    data["margin"] = ""
    assert client.post(path, data).status_code == 302
    step.refresh_from_db()
    assert step.amount_field == amount and step.margin is None
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["step"]["margin"] == "0.0000"
    assert event.after["step"]["margin"] is None
    assert event.reason == data["reason"]


@pytest.mark.parametrize("replace", [True, False])
def test_restoring_client_step_requires_amount_review(client, admin, pickup, replace):
    amount = pickup.fields.get(key="count")
    replacement = pickup.fields.create(
        key="total", label="Total coolers", kind=FieldKind.NUMBER, audience=Audience.SHOWN
    )
    margin = Decimal("0.1250") if replace else None
    config = {"client_approval": True, "people": [], "amount_field": amount, "margin": margin}
    step = save(admin, pickup, **config)
    save(admin, pickup, **config, step_id=step.pk, active=False, reason="Pause reviews.")
    update_field(
        actor=admin,
        field_id=amount.pk,
        expected_revision=amount.revision,
        audience=Audience.STAFF,
        reason="Keep the original count internal.",
    )
    client.force_login(admin)
    path = url("edit", step)
    data = draft(
        pickup,
        admin,
        people=[],
        client_approval="on",
        active="on",
        margin=str(margin) if replace else "",
        reason="Resume reviews.",
    )
    for page in (
        client.get(path),
        client.post(path, {**data, "adjust": "advanced"}),
        client.post(path, data),
        client.post(path, {**data, "amount_field": amount.pk, "adjust": "advanced"}),
        client.post(path, {**data, "amount_field": amount.pk}),
    ):
        field = str(page.context["form"]["amount_field"])
        assert 'value="unavailable" selected' in field and "Unavailable amount field" in field
        assert amount.label not in field

    refused = client.post(path, {**data, "amount_field": "unavailable"}).context["form"]
    assert "No amount" in refused.errors["amount_field"][0]
    if replace:
        cleared = client.post(path, {**data, "amount_field": ""}).context["form"]
        assert "margin" in cleared.errors
    step.refresh_from_db()
    assert not step.active and step.amount_field == amount and step.margin == margin
    assert revision_of(pickup) == data["expected_revision"]
    assert AuditEvent.objects.filter(action="approval_step.updated").count() == 1

    data["amount_field"] = replacement.pk if replace else ""
    assert client.post(path, data).status_code == 302
    step.refresh_from_db()
    assert step.active and step.amount_field == (replacement if replace else None)
    assert step.margin == margin
    event = AuditEvent.objects.get(
        action="approval_step.updated", actor=admin, reason=data["reason"]
    )
    assert event.before["step"]["amount_field"] == amount.pk
    assert event.after["step"]["amount_field"] == step.amount_field_id


@pytest.mark.django_db(transaction=True)
def test_client_approval_amount_field_cannot_change_while_publishing(admin, pickup):
    amount = pickup.fields.get(key="count")
    revision = revision_of(pickup)
    barrier = Barrier(2)

    def attempt(operation):
        try:
            barrier.wait(timeout=10)
            operation()
        except ValidationError as exc:
            assert "changed after you opened it" in str(
                exc
            ) or "active client approval step" in str(exc)
            return False
        finally:
            connections.close_all()
        return True

    def publish():
        save(
            admin,
            pickup,
            expected_revision=revision,
            client_approval=True,
            people=[],
            amount_field=amount,
        )

    def reclassify():
        update_field(
            actor=admin,
            field_id=amount.pk,
            expected_revision=amount.revision,
            holds_patient_information=True,
            reason="Protect the answer.",
        )

    with ThreadPoolExecutor(max_workers=2) as workers:
        published, changed = workers.map(attempt, [publish, reclassify])
    assert published != changed
    assert pickup.approval_steps.filter(amount_field=amount, active=True).exists() == published
    amount.refresh_from_db()
    assert amount.holds_patient_information == changed


@pytest.mark.parametrize(
    "values",
    [{"t0_0_values": '["high","urgent"]'}, {"t0_0_value": ["high", "urgent"]}],
    ids=["compact", "repeated"],
)
def test_approval_condition_keeps_values_on_refresh_and_save(client, admin, pickup, values):
    client.force_login(admin)
    endpoint = url("add", pickup)
    data = draft(
        pickup,
        admin,
        counts="1",
        t0_0_field="priority",
        t0_0_previous="priority",
        t0_0_op="in",
        **values,
    )
    refreshed = client.post(endpoint, {**data, "adjust": "advanced"})
    assert refreshed.context["form"]["t0_0_value"].value() == ["high", "urgent"]
    invalid = client.post(endpoint, {**data, "position": 0})
    assert invalid.context["form"].errors.keys() == {"position"}
    assert invalid.context["form"]["t0_0_value"].value() == ["high", "urgent"]
    assert not pickup.approval_steps.exists()
    assert client.post(endpoint, data).status_code == 302
    assert pickup.approval_steps.get().conditions == {
        "all": [{"field": "priority", "op": "in", "value": ["high", "urgent"]}]
    }


def test_narrowing_an_approval_condition_requires_one_priority(client, admin, pickup):
    conditions = {"all": [{"field": "priority", "op": "in", "value": ["high", "urgent"]}]}
    step = save(admin, pickup, conditions=conditions)
    client.force_login(admin)
    path = url("edit", step)
    data = draft(
        pickup,
        admin,
        active="on",
        reason="Ask only on high priority tickets.",
        counts="1",
        t0_0_field="priority",
        t0_0_previous="priority",
        t0_0_op="eq",
    )
    ambiguous = {**data, "t0_0_values": '["high","urgent"]'}
    refreshed = client.post(path, {**ambiguous, "adjust": "t0_0_op"}).context["form"]
    assert not refreshed["t0_0_value"].value()
    assert client.post(path, ambiguous).context["form"].has_error("t0_0_value", "required")
    assert revision_of(pickup) == data["expected_revision"]
    assert not AuditEvent.objects.filter(action="approval_step.updated").exists()
    assert client.post(path, {**data, "t0_0_value": "high"}).status_code == 302
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["step"]["conditions"] == conditions
    assert event.after["step"]["conditions"]["all"] == [
        {"field": "priority", "op": "eq", "value": "high"}
    ]


def test_approval_condition_rejects_unavailable_or_conflicting_values(client, admin, pickup):
    client.force_login(admin)
    endpoint = url("add", pickup)
    data = draft(
        pickup,
        admin,
        counts="1",
        t0_0_field="priority",
        t0_0_previous="priority",
        t0_0_op="in",
        t0_0_values='["high","unavailable"]',
    )
    response = client.post(endpoint, data)
    assert response.context["form"].has_error("t0_0_value", "invalid_choice")
    assert client.post(endpoint, {**data, "t0_0_value": "normal"}).status_code == 400
    assert not pickup.approval_steps.exists()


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


def test_trial_checks_all_selected_items_and_rejects_stale_lists(client, admin, pickup, catalog):
    client.force_login(admin)
    key = f"answer.{pickup.fields.get(key='items').pk}"
    ids = [str(item.pk) for item in catalog.items.filter(is_active=True)]
    retired = str(catalog.items.get(is_active=False).pk)
    save(admin, pickup, conditions={"all": [{"field": key, "op": "eq", "value": ids[0]}]})
    endpoint = url("trial", pickup)
    data = {"expected_revision": revision_of(pickup)}
    packed = f"{key}-values"
    before = AuditEvent.objects.count()
    for values in ({key: ids}, {packed: json.dumps(ids)}):
        page = client.post(endpoint, {**data, **values})
        assert page.context["results"][0]["result"] == "Ask first"
        assert page.context["form"][key].value() == ids

    stale = client.post(endpoint, {**data, packed: json.dumps([*ids, retired])})
    assert key in stale.context["form"].errors and "results" not in stale.context
    assert stale.context["form"][key].value() == [*ids, retired]
    assert "Remove unavailable choices" in str(stale.context["form"][key])
    assert f'value="{retired}"' not in str(stale.context["form"][key])
    for invalid in ({packed: "["}, {packed: r'["\ud800"]'}, {packed: json.dumps(ids), key: ids[0]}):
        assert client.post(endpoint, {**data, **invalid}).status_code == 400
    assert not ServiceRequest.objects.exists()
    assert AuditEvent.objects.count() == before


def test_trial_does_not_treat_a_list_as_a_single_answer(client, admin, pickup):
    client.force_login(admin)
    key = f"answer.{pickup.fields.get(key='handling').pk}"
    save(admin, pickup, conditions={"all": [{"field": key, "op": "eq", "value": "Frozen"}]})
    choices = ["Room temperature", "Frozen"]
    for values in ({key: choices}, {f"{key}-values": json.dumps(choices)}):
        page = client.post(
            url("trial", pickup), {"expected_revision": revision_of(pickup), **values}
        )
        assert key in page.context["form"].errors and "results" not in page.context


def approval_table(admin, agent, pickup):
    config = {
        "actor": admin,
        "template": pickup,
        "name": "Office",
        "purpose": "approvers",
        "content": f"priority,approvers\nhigh,{agent.pk}\n".encode(),
    }
    preview = services.preview_import(**config)
    return services.import_table(
        **config, expected_version=0, digest=preview.digest, reason="Select the supervisor."
    ).table


@pytest.mark.parametrize("source", ["team", "table"])
def test_omitted_approver_source_keeps_preset_in_use(
    client, admin, agent, pickup, logistics, source
):
    if source == "team":
        TeamMembership.objects.create(user=agent, team=logistics)
        choice = logistics
    else:
        choice = approval_table(admin, agent, pickup)
    step = Step.objects.create(
        template=pickup,
        preset=True,
        name="Order review",
        key="review",
        position=1,
        instructions="Confirm the address.",
        **{source: choice},
    )
    client.force_login(admin)
    path = url("edit", step)
    data = draft(pickup, admin, people=[], active="on")
    for page in (client.post(path, {**data, "adjust": "advanced"}), client.post(path, data)):
        assert page.context["form"][source].value() == str(choice.pk)
    assert revision_of(pickup) == data["expected_revision"]

    data["reason"] = "Rename the review."
    assert client.post(path, data).status_code == 302
    assert not plan(admin, pickup)["rows"][0]["dormant"]
    event = AuditEvent.objects.get(action="approval_step.updated", actor=admin)
    assert event.before["step"][source] == event.after["step"][source] == choice.pk

    data.update(expected_revision=revision_of(pickup), reason="Pause reviews.")
    data[source] = ""
    assert client.post(path, data).status_code == 302
    assert plan(admin, pickup)["rows"][0]["dormant"]
    event = AuditEvent.objects.get(
        action="approval_step.updated", actor=admin, reason=data["reason"]
    )
    assert event.before["step"][source] == choice.pk
    assert event.after["step"][source] is None


def test_trial_uses_published_version_and_reports_unstaffed_row(client, admin, agent, pickup):
    table = approval_table(admin, agent, pickup)
    with pytest.raises(ValidationError):
        save(admin, pickup, table=table)
    with pytest.raises(ValidationError, match="Clear the named staff"):
        save(admin, pickup, table=table, people=[], client_approval=True)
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
    assert b"Dormant</span>" in client.get(detail).content
    signed_preset = draft(
        pickup, admin, active="on", people=[], require_signature="on", reason="Sign office review."
    )
    assert client.post(url("edit", step), signed_preset).status_code == 302
    page = client.get(detail)
    assert b"Dormant</span>" in page.content and SIGNATURE_INDICATOR in page.content
    trial = client.post(url("trial", pickup), {"expected_revision": revision_of(pickup)})
    assert b"Dormant" in trial.content and SIGNATURE_INDICATOR not in trial.content

    data = draft(
        pickup, admin, active="on", require_signature="on", reason="Assign the named reviewers."
    )
    assert client.post(url("edit", step), data).status_code == 302
    assert b"Dormant</span>" not in client.get(detail).content
    stale = client.post(url("edit", step), {**data, "name": "Another title"})
    assert b"Reload and review" in stale.content and b"Another title" in stale.content
    assert b"Reload and review" in client.post(url("trial", pickup), data).content
    step.refresh_from_db()
    assert step.name == "Office review" and step.people.get() == admin
    assert step.require_signature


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


@pytest.mark.parametrize(("op", "expected"), [("in", ["high"]), ("eq", "high")])
def test_approval_refresh_flags_a_choice_lost_from_the_list(client, admin, pickup, op, expected):
    client.force_login(admin)
    endpoint = url("add", pickup)
    data = draft(
        pickup,
        admin,
        counts="1",
        t0_0_field="priority",
        t0_0_previous="priority",
        t0_0_op="in",
        t0_0_values='["high","unavailable"]',
        adjust="advanced",
    )
    page = client.post(endpoint, data)
    assert "Remove unavailable choices" in page.text
    assert page.context["form"]["t0_0_previous"].value() == "review:priority"
    data.pop("adjust")
    data.pop("t0_0_values")
    data.update(advanced="on", t0_0_op=op, t0_0_value="high", t0_0_previous="review:priority")
    assert "t0_0_confirm" in client.post(endpoint, data).context["form"].errors
    assert not pickup.approval_steps.exists()
    assert client.post(endpoint, {**data, "t0_0_confirm": "on"}).status_code == 302
    assert pickup.approval_steps.get().conditions["all"][0]["value"] == expected
