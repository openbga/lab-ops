"""A ticket keeps its original decision after a correction, retirement or manual exception."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from desk import services
from locations.models import PerformingLaboratory, Region
from request_forms.models import FieldKind, RequestTemplate, TemplateField
from request_forms.services import correct_values
from request_forms.tests.conftest import definition_of
from request_forms.tests.test_values import current, staff_raise
from routing import placement
from routing.models import Event, Outcome
from routing.services import create_rule
from teams.models import Team

from .test_contract import new_request, selection
from .test_portal import main

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("dispatcher", "admin")


@pytest.fixture
def intake(admin, accessioning):
    Region.objects.create(name="North")
    return placement.save(
        actor=admin,
        definition=placement.Definition("Sample intake", str(accessioning.pk), country="CA"),
        reason="Assign incoming work",
    )


def test_corrected_country_and_exception_keep_original_decision(
    agent, category, client, admin, intake, accessioning, quality, join, make_user
):
    ticket = new_request(agent, category, country="CA")
    placement.retire(actor=admin, rule=intake, expected_revision=1, reason="Coverage changed")
    detail = reverse("desk:request-detail", args=[ticket.pk])
    url = reverse("desk:request-assign", args=[ticket.pk])
    client.force_login(agent)
    assert "Review placement" not in main(client.get(detail))
    ticket = services.correct_country(
        actor=agent, request=ticket, expected_revision=1, country="US", reason="Confirmed"
    )
    assert ticket.team == accessioning
    assert "placed before the country was corrected" in main(client.get(detail))

    join(agent, quality, lead=True)
    join(agent, accessioning)
    page = main(client.get(url))
    assert "Sample intake (revision 1)" in page
    assert quality.name not in page
    with pytest.raises(PermissionDenied, match="placement exception"):
        services.assign(
            actor=agent, request=ticket, expected_revision=2, team=quality, reason="New schedule"
        )
    ticket = services.assign(
        actor=agent, request=ticket, expected_revision=2, team=accessioning, assignee=agent
    )
    assert "Review placement" in main(client.get(detail))
    assert not ticket.entries.filter(event_data__has_key="placement_revision_id").exists()

    lead = make_user("source_lead", "technical")
    join(lead, accessioning, lead=True)
    client.force_login(lead)
    payload = {"expected_revision": ticket.revision, "assign_to": f"{quality.pk}:"}
    refused = client.post(url, {**payload, "reason": "  "})
    assert "reason" in refused.context["form"].errors
    assert refused.context["form"]["assign_to"].value() == payload["assign_to"]
    create_rule(
        actor=admin,
        name="Return to intake",
        event=Event.ASSIGNED,
        conditions={"all": []},
        team=accessioning,
        reason="Routing test",
    )
    assert client.post(url, {**payload, "reason": "Local coverage"}).status_code == 302
    ticket.refresh_from_db()
    assert ticket.team == quality and ticket.assignee is None
    assert ticket.rule_runs.get(event=Event.ASSIGNED).outcome == Outcome.KEPT
    page = main(client.get(detail))
    assert "Review placement" not in page
    assert "Accessioning · Sample intake (revision 1)" in page
    assert "Exception to Sample intake (revision 1)" in page
    assert "Local coverage" not in page
    audit = AuditEvent.objects.get(action="request.assigned", reason="Local coverage")
    assert audit.actor == lead and audit.after["placement_revision_id"] == intake.current_id
    client.force_login(admin)
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert "Local coverage" in history and "Exception to Sample intake (revision 1)" in history


def test_bulk_assignment_checks_only_matching_placements(agent, admin, category, intake, quality):
    fallback = new_request(agent, category, country="US")
    placed = new_request(agent, category, country="CA")
    selected = selection([fallback, placed])
    with pytest.raises(PermissionDenied):
        services.bulk_assign(actor=agent, selected=selected, team=quality, reason="Staff rotation")
    with pytest.raises(ValidationError, match="reason"):
        services.bulk_assign(actor=admin, selected=selected, team=quality)
    assert selection([fallback, placed]) == selected
    assert services.bulk_assign(actor=agent, selected=selection([fallback]), team=quality) == 1
    assert (
        services.bulk_assign(
            actor=admin, selected=selection([placed]), team=quality, reason="Staff rotation"
        )
        == 1
    )
    assert (
        placed.entries.get(author=admin, event_action="assigned").event_data[
            "placement_revision_id"
        ]
        == intake.current_id
    )


def test_fallback_laboratory_transfer_preserves_the_chosen_team(agent, admin, category):
    lab = PerformingLaboratory.objects.create(name="North", code="NORTH")
    target = Team.objects.create(name="North intake", slug="north", laboratory=lab)
    other = Team.objects.create(name="North support", slug="support", laboratory=lab)
    ticket = new_request(agent, category)
    create_rule(
        actor=admin,
        name="Redirect",
        event=Event.ASSIGNED,
        conditions={"all": []},
        team=other,
        reason="Routine transfers",
    )
    moved = services.assign(
        actor=admin, request=ticket, expected_revision=1, team=target, reason="Planned work"
    )
    assert moved.team == target and moved.laboratory == lab
    assert moved.rule_runs.get().outcome == Outcome.KEPT


@pytest.mark.parametrize("regional", [False, True])
def test_only_regional_choice_corrections_prompt_review(
    agent, category, admin, accessioning, quality, client, regional
):
    template = RequestTemplate.objects.create(name="Courier", key="courier", category=category)
    choice = TemplateField.objects.create(
        template=template,
        key="route",
        label="Service",
        kind=FieldKind.CHOICE,
        choices=["Blue sample", "Yellow sample"],
    )
    TemplateField.objects.create(
        template=template, key="notes", label="Notes", kind=FieldKind.SHORT_TEXT
    )
    if regional:
        Region.objects.create(name="North")
        placement.save(
            actor=admin,
            reason="Choose by service",
            definition=placement.Definition(
                "Courier intake",
                str(accessioning.pk),
                field=f"answer.{choice.pk}",
                answer="Blue sample",
            ),
        )
    ticket = staff_raise(agent, template, {"route": "Blue sample"})
    client.force_login(admin)
    detail = reverse("desk:request-detail", args=[ticket.pk])
    correct_values(
        actor=agent,
        request=ticket,
        expected_definition=definition_of(ticket),
        values={"notes": "Confirmed"},
        expected={"notes": None},
        reason="Recorded the caller’s confirmation.",
    )
    assert "Review placement" not in main(client.get(detail))
    if regional:
        create_rule(
            actor=admin,
            name="Later correction",
            event=Event.ANSWER,
            conditions={"all": []},
            team=quality,
            reason="Review changed details",
        )
    correct_values(
        actor=agent,
        request=ticket,
        expected_definition=definition_of(ticket),
        values={"route": "Yellow sample"},
        expected={"route": current(ticket)["route"].pk},
        reason="Different service",
    )
    page = client.get(detail)
    assert ("placed before a form choice changed" in main(page)) is regional
    if regional:
        ticket.refresh_from_db()
        assert (
            ticket.team == accessioning
            and ticket.rule_runs.get(event=Event.ANSWER).outcome == Outcome.REVIEW
        )
        trace = [e.phrase for e in page.context["entries"] if e.event_action]
        trace.append(main(client.get(reverse("desk:request-history", args=[ticket.pk]))))
        trace.append(main(client.get(reverse("desk:request-assign", args=[ticket.pk]))))
        assert all("Blue sample" not in item and "Yellow sample" not in item for item in trace)
