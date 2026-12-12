"""Competency pages retain entries, respect scope, and reflect current and past decisions."""

from datetime import timedelta

import pytest
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from documents.services import laboratory_today
from training.competence import services
from training.competence.models import Assessment, Authorization, Withdrawal

pytestmark = pytest.mark.django_db


def page(name, *args):
    return reverse(f"training:competence:{name}", args=args)


def _assessment(lead, person, area, **changes):
    today = laboratory_today()
    return services.record_assessment(
        actor=lead,
        person=person,
        area=area,
        **(
            {
                "assessed_on": today,
                "assessor": "Robin Example",
                "assessor_role": "Shift supervisor",
                "outcome": "pass",
                "repeat_months": 6,
                "elements": [
                    {"name": "Desk checklist", "assessed_on": today, "method": "Walkthrough"}
                ],
            }
            | changes
        ),
    )


def _assessment_data(**changes):
    today = laboratory_today()
    return {
        "assessed_on": today,
        "assessor": "Robin Example",
        "assessor_role": "Shift supervisor",
        "outcome": "pass",
        "repeat_months": 6,
        "note": "Synthetic note.",
        "elements-TOTAL_FORMS": 1,
        "elements-INITIAL_FORMS": 0,
        "elements-0-name": "Desk checklist",
        "elements-0-assessed_on": today,
        "elements-0-method": "Walkthrough",
        **changes,
    }


def test_disabled_module_hides_routes_and_staff_lookup(client, lead):
    client.force_login(lead)
    for route in (
        page("list"),
        page("assessment", 1),
        page("record"),
        page("reassess", 1),
        page("correct", 1),
        page("void", 1),
        page("authorization", 1),
        page("grant"),
        page("regrant", 1),
        page("withdraw", 1),
        reverse("lookup", args=["training-attendees"]),
    ):
        assert client.get(route).status_code == 404


def test_combined_register_scopes_both_types_and_searches_server_side(
    client, module_on, lead, tech, portal
):
    own = _assessment(lead, tech, "Dispatch desk handoff")
    other = _assessment(lead, lead, "Shift briefing")
    grant = services.grant_authorization(
        actor=lead,
        person=tech,
        task="Book a dispatch slot",
        authorizer="Robin Example",
        granted_on=laboratory_today(),
    )
    private_grant = services.grant_authorization(
        actor=lead,
        person=lead,
        task="Assign a desk rota",
        authorizer="Robin Example",
        granted_on=laboratory_today(),
    )
    client.force_login(lead)
    register = page("list")
    response = client.get(register, {"q": "desk", "sort": "label"})
    assert response.status_code == 200
    assert [item["label"] for item in response.context["page_obj"]] == [
        "Assign a desk rota",
        "Dispatch desk handoff",
    ]
    response = client.get(register, {"person": tech.pk, "sort": "label"})
    assert [item["label"] for item in response.context["page_obj"]] == [
        "Book a dispatch slot",
        "Dispatch desk handoff",
    ]
    response = client.get(register, {"kind": "authorization"})
    assertNotContains(response, "Dispatch desk handoff")
    assertContains(response, "Book a dispatch slot")

    client.force_login(tech)
    response = client.get(register)
    assertContains(response, "Dispatch desk handoff")
    assertContains(response, "Book a dispatch slot")
    assertNotContains(response, "Shift briefing")
    assertNotContains(response, "Assign a desk rota")
    assertNotContains(response, f'href="{page("record")}"')
    assertContains(client.get(page("assessment", own.record_id)), "Desk checklist")
    assertContains(client.get(page("authorization", grant.record_id)), "Robin Example")
    assert client.get(page("assessment", other.record_id)).status_code == 404
    assert client.get(page("authorization", private_grant.record_id)).status_code == 404
    assert client.get(page("correct", own.record_id)).status_code == 403
    assert client.post(page("withdraw", grant.record_id)).status_code == 403
    assert client.post(page("record"), _assessment_data(person=tech.pk)).status_code == 403
    assert Assessment.objects.count() == 2
    assert not Withdrawal.objects.exists()
    client.force_login(portal)
    assert client.get(register).status_code == 403
    assert client.get(page("authorization", grant.record_id)).status_code == 403


def test_assessment_draft_error_and_correction_keep_elements(client, module_on, lead, tech):
    client.force_login(lead)
    record = page("record")
    data = _assessment_data(person=tech.pk, area="Dispatch desk handoff")
    draft = client.post(record, data | {"element_action": "add"}, HTTP_X_VR_FORM="1")
    assertContains(draft, 'name="elements-1-name"')
    assertContains(draft, "Desk checklist")
    assert draft.context["formset"].forms[1].fields["name"].widget.attrs["autofocus"]
    assert not Assessment.objects.exists()

    two = data | {
        "elements-TOTAL_FORMS": 2,
        "elements-1-name": "Desk checklist",
        "elements-1-assessed_on": laboratory_today(),
        "elements-1-method": "Questions",
    }
    response = client.post(record, two)
    assertContains(response, "This element is already listed above.")
    assertContains(response, "Questions")
    assert not Assessment.objects.exists()
    response = client.post(record, two | {"elements-1-name": "Dispatch queue"})
    assessment = Assessment.objects.get()
    detail = page("assessment", assessment.record_id)
    assertRedirects(response, detail)
    assertContains(client.get(detail), assessment.next_on.isoformat())
    assertContains(client.get(detail), "Dispatch queue")

    correct = page("correct", assessment.record_id)
    correction = two | {
        "expected_revision": assessment.revision,
        "elements-INITIAL_FORMS": 2,
        "elements-0-method": "Observed handoff",
        "elements-1-name": "Dispatch queue",
        "elements-1-DELETE": "on",
        "reason": "Clarify the assessment record.",
    }
    assertRedirects(client.post(correct, correction), detail)
    updated = Assessment.objects.get(number=2)
    assert list(updated.elements.values_list("name", flat=True)) == ["Desk checklist"]
    response = client.get(detail)
    assertContains(response, "Assessment corrected")
    assertContains(response, "Clarify the assessment record.")
    assertContains(response, "Observed handoff")
    assertContains(response, "Questions")
    stale = client.post(correct, correction | {"reason": "Kept draft correction."})
    assertContains(stale, "This record changed after you opened it.")
    assertContains(stale, "Kept draft correction.")
    assertNotContains(stale, 'type="submit">Save correction</button>')
    assert Assessment.objects.count() == 2

    reassess = client.get(page("reassess", assessment.record_id))
    assertContains(reassess, "Desk checklist")
    assertNotContains(reassess, "Observed handoff")
    void = page("void", assessment.record_id)
    assertRedirects(
        client.post(void, {"expected_revision": updated.revision, "reason": "Wrong area."}), detail
    )
    response = client.get(detail)
    assertContains(response, "Voided")
    assertContains(response, "Wrong area.")
    assertNotContains(response, "Next due <time")
    assertContains(response, "Next due")
    assert response.context["entry"].next_on is None


def test_grant_withdraw_and_regrant_require_current_dates_and_attribution(
    client, module_on, lead, tech
):
    client.force_login(lead)
    today = laboratory_today()
    grant = page("grant")
    new = {
        "person": tech.pk,
        "task": "Book a dispatch slot",
        "authorizer": "Robin Example",
        "granted_on": today,
        "note": "Dispatch desk coverage.",
    }
    response = client.post(grant, new | {"granted_on": today + timedelta(days=1)})
    assertContains(response, "Enter today or an earlier date.")
    assertContains(response, "Dispatch desk coverage.")
    assert not Authorization.objects.exists()
    response = client.post(grant, new)
    authorization = Authorization.objects.get()
    detail = page("authorization", authorization.record_id)
    assertRedirects(response, detail)
    assertContains(client.get(detail), "Active")
    withdraw = page("withdraw", authorization.record_id)
    fields = {
        "expected_revision": authorization.revision,
        "withdrawn_on": today,
        "withdrawn_by": "Sydney Example",
    }
    assertContains(client.post(withdraw, fields), "This field is required.")
    assert not Withdrawal.objects.exists()
    assertRedirects(client.post(withdraw, fields | {"reason": "Coverage ended."}), detail)
    withdrawal = Withdrawal.objects.get()
    response = client.get(detail)
    assertContains(response, "Sydney Example")
    assertContains(response, "Authorization withdrawn")
    assertContains(response, "Coverage ended.")
    assertContains(client.post(withdraw, fields | {"reason": "Kept draft."}), "Kept draft.")
    regrant = page("regrant", authorization.record_id)
    response = client.post(
        regrant,
        {
            "expected_revision": withdrawal.authorization.revision,
            "authorizer": "Pat Example",
            "granted_on": today,
        },
    )
    assertRedirects(response, detail)
    response = client.get(detail)
    assertContains(response, "Authorization regranted")
    assertContains(response, "Pat Example")
    assertContains(response, "Coverage ended.")
    assert Authorization.objects.count() == 2


def test_staff_link_keeps_departed_persons_records(client, module_on, lead, tech):
    entry = _assessment(lead, tech, "Dispatch desk handoff")
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    client.force_login(lead)
    response = client.get(page("list"), {"person": tech.pk})
    assertContains(response, "Dispatch desk handoff")
    assert [item["record_id"] for item in response.context["page_obj"]] == [entry.record_id]
    response = client.get(page("assessment", entry.record_id))
    assertContains(response, "This staff member is no longer eligible for new records.")
    assertContains(response, f'href="{page("correct", entry.record_id)}"')
    assertNotContains(response, f'href="{page("reassess", entry.record_id)}"')
    response = client.get(page("reassess", entry.record_id))
    assertContains(response, "This staff member is no longer eligible for new records.")
    assertNotContains(response, 'type="submit">Record reassessment</button>')
