"""The external event register, assignment pickers, corrections and linked records."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from nonconformance import proficiency
from nonconformance.models import Nonconformance, ProficiencyEvent
from nonconformance.tests.test_pages import main
from nonconformance.tests.test_proficiency_domain import (
    details as details,
)
from nonconformance.tests.test_proficiency_domain import (
    event as event,
)
from nonconformance.tests.test_proficiency_domain import (
    signed as signed,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def url(action, event=None):
    return reverse(f"nonconformance:proficiency-{action}", args=[] if event is None else [event.pk])


def inputs(event):
    return {
        "program": event.program,
        "reference": event.reference,
        "due_on": event.due_on.isoformat(),
        "laboratory": event.laboratory_id,
        "analyst": event.analyst_id,
        "director": event.director_id,
    }


@pytest.mark.parametrize(
    "action", ["list", "detail", "create", "edit", "analyst", "director", "evaluate"]
)
def test_staff_only_and_module_gated(client, event, action, portal, no_role, lead, module_on):
    path = url(action, None if action in {"list", "create"} else event)
    assert client.get(path).status_code == 302
    for user in (portal, no_role):
        client.force_login(user)
        response = client.get(path)
        assert response.status_code == 403
        assert event.reference not in response.text
        if action not in {"list", "detail"}:
            assert client.post(path).status_code == 403
    client.force_login(lead)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    for response in (client.get(path), client.post(path)):
        assert response.status_code == 404
        assert "no-store" in response["Cache-Control"]


def test_staff_read_the_register_but_only_assignees_sign_and_managers_write(
    client, event, tech, lead, agent
):
    client.force_login(agent)
    assert event.number in client.get(url("list")).text
    detail = client.get(url("detail", event))
    assert "no-store" in detail["Cache-Control"]
    assert event.reference in detail.text
    assert reverse("record_history:detail", args=["proficiency", event.pk]) in detail.text
    for action in ("create", "edit", "analyst", "director", "evaluate"):
        target = url(action, None if action == "create" else event)
        assert f'href="{target}"' not in detail.text
        assert client.get(target).status_code == 403
        assert client.post(target, inputs(event)).status_code == 403
    client.force_login(tech)
    assert url("analyst", event) in client.get(url("detail", event)).text
    client.force_login(lead)
    assert client.get(url("analyst", event)).status_code == 403
    assert client.get(url("director", event)).status_code == 403
    assert client.get(url("evaluate", event)).url == url("detail", event)
    assert event.revision == ProficiencyEvent.objects.get().revision


@pytest.mark.parametrize("role", ["analyst", "director"])
def test_remote_assignment_search_and_paging(
    client, role, make_user, lead, admin, agent, portal, no_role, module_on
):
    path = reverse("lookup", args=[f"proficiency-{role}s"])
    for user in (agent, portal, no_role):
        client.force_login(user)
        assert client.get(path).status_code == 403
    make_user("former", "supervisor", is_active=False)
    client.force_login(lead)
    options = client.get(path).json()["results"]
    expected = {str(admin.pk), str(lead.pk)}
    if role == "analyst":
        expected.add(str(agent.pk))
    assert {item["value"] for item in options} == expected
    for i in range(21):
        make_user(f"reviewer{i:02d}", "supervisor")
    first = client.get(path, {"q": "REVIEWER"}).json()
    assert first["more"] and len(first["results"]) == 20
    last = client.get(path, {"q": "reviewer", "page": 2}).json()
    assert not last["more"] and [row["text"] for row in last["results"]] == ["reviewer20"]
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert client.get(path).status_code == 404


def test_register_filters_use_either_assignment_and_keep_inactive_laboratories(
    client, lead, admin, tech, agent, event, details
):
    other = proficiency.create_event(
        actor=lead,
        **{
            **details,
            "analyst": agent,
            "director": admin,
            "reference": "R-09",
            "laboratory": None,
            "due_on": timezone.localdate() + timedelta(days=5),
        },
    )
    event.laboratory.is_active = False
    event.laboratory.save(update_fields=["is_active"])
    client.force_login(tech)
    path = url("list")

    def rows(**filters):
        return list(client.get(path, filters).context["page_obj"])

    assert rows() == [event, other]
    assert rows(sort="-due_on") == [other, event]
    assert rows(assignment="mine") == [event]
    assert rows(q="spr-01", laboratory=event.laboratory_id) == [event]
    assert rows(q="program", laboratory="organization") == [other]
    # The previous sort is saved for this account.
    assert rows(status="analyst") == [other, event]
    assert rows(status="unknown") == []
    assert rows(laboratory="0") == []
    assert rows(assignment="unknown") == []
    client.force_login(admin)
    assert rows(assignment="mine") == [other]
    assert "Overdue" in main(client.get(path))


def test_create_empty_state_and_rejected_assignment_preserve_input(
    client, admin, tech, lead, details
):
    path = url("create")
    client.force_login(admin)
    assert "No proficiency events yet" in client.get(url("list")).text
    data = {
        **details,
        "analyst": lead.pk,
        "director": lead.pk,
        "laboratory": details["laboratory"].pk,
        "due_on": details["due_on"].isoformat(),
    }
    form = client.post(path, data).context["form"]
    assert "director" in form.errors
    assert form["reference"].value() == data["reference"]
    assert not ProficiencyEvent.objects.exists()
    assert "director" in client.post(path, {**data, "director": tech.pk}).context["form"].errors
    saved = client.post(path, {**data, "analyst": tech.pk})
    current = ProficiencyEvent.objects.get()
    assert saved.url == url("detail", current)
    assert current.analyst == tech and current.director == lead


def test_ineligible_assignment_blocks_signing_until_corrected(client, event, lead, tech):
    event.director.groups.clear()
    client.force_login(tech)
    detail = client.get(url("detail", event))
    assert "Check assignments" in detail.text
    assert f'href="{url("analyst", event)}"' not in detail.text
    client.force_login(lead)
    data = {**inputs(event), "director": lead.pk, "expected_revision": event.revision}
    before = client.post(url("edit", event), data)
    assert "reason" in before.context["form"].errors
    after = client.post(url("edit", event), {**data, "reason": "Reassign the review."})
    assert after.url == url("detail", event)
    client.force_login(tech)
    assert url("analyst", event) in client.get(after.url).text


def test_correct_signed_details_keeps_reason_and_refuses_stale_changes(client, signed, lead):
    client.force_login(lead)
    path = url("edit", signed)
    assert "New sign-offs required" in client.get(path).text
    data = {
        **inputs(signed),
        "reference": "SPR-02",
        "expected_revision": signed.revision,
        "reason": "Corrected reference from program notice.",
    }
    response = client.post(path, data)
    assert response.url == url("detail", signed)
    detail = client.get(response.url)
    assert "Awaiting analyst" in detail.text
    assert data["reason"] in detail.text
    stale = client.post(path, {**data, "reference": "SPR-03"})
    assert proficiency.STALE in stale.text
    assert stale.context["form"]["reference"].value() == "SPR-03"
    signed.refresh_from_db()
    assert not signed.analyst_sign_off_id and not signed.director_sign_off_id
    assert signed.reference == data["reference"]


def test_evaluation_corrections_and_reciprocal_link(client, signed, lead, agent):
    client.force_login(lead)
    detail = url("detail", signed)
    path = url("evaluate", signed)
    data = {
        "expected_revision": signed.revision,
        "score": "  08.00 points  ",
        "evaluation": "Outcome supplied with the report.",
    }
    assert "acceptable" in client.post(path, data).context["form"].errors
    assert client.post(path, {**data, "acceptable": "true"}).url == detail
    signed.refresh_from_db()
    assert signed.score == data["score"] and signed.nonconformance_id is None
    assert client.get(url("edit", signed)).url == detail
    assert f'href="{url("edit", signed)}"' not in client.get(detail).text
    data.update(expected_revision=signed.revision, acceptable="false")
    invalid = client.post(path, data).context["form"]
    assert set(invalid.errors) == {"severity", "reason"}
    assert not Nonconformance.objects.exists()
    data.update(severity="minor", reason="Program issued a new report.")
    assert client.post(path, data).url == detail
    signed.refresh_from_db()
    nc = Nonconformance.objects.get()
    assert signed.nonconformance_id == nc.pk
    assert "severity" not in client.get(path).context["form"].fields
    assert (
        client.post(path, {**data, "expected_revision": signed.revision, "acceptable": "true"}).url
        == detail
    )
    client.force_login(agent)
    nc_path = reverse("nonconformance:detail", args=[nc.pk])
    current = client.get(detail)
    assert nc_path in current.text
    assert detail in client.get(nc_path).text
    assert "Overdue" not in main(current)
    assert current.context["event"].score == data["score"]
    assert list(client.get(url("list"), {"status": "acceptable"}).context["page_obj"]) == [signed]
