"""The database and the operator's documentation agree with the recorded reading history."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from documents import services
from documents.models import ReadingAssignment, ReadingRequest
from teams.services import add_member

from .test_flow import fresh, new_document
from .test_reading_requests import ack, assign, release, remove
from .test_reviews import at

pytestmark = pytest.mark.django_db


def test_database_and_service_agree_on_a_reason_made_entirely_of_next_line_characters(
    module_on, lead, team, tech
):
    document = new_document(lead, team)
    assignment, _ = assign(lead, document, person=tech)
    reason = "\N{NEXT LINE}"
    assert reason.isspace()
    with pytest.raises(ValidationError, match="A reason is required"):
        remove(lead, document, assignment, reason)
    with pytest.raises(IntegrityError), transaction.atomic():
        ReadingAssignment.objects.filter(pk=assignment.pk).update(
            removed_at=timezone.now(), removed_by=lead, removal_reason=reason
        )


def test_architecture_names_the_team_lock_taken_by_a_reading_assignment(module_on, lead, team):
    document = new_document(lead, team)
    with CaptureQueriesContext(connection) as queries:
        assign(lead, document, team=team)
    modes = {
        match.group()
        for query in queries.captured_queries
        if 'FROM "teams_team" WHERE "id" = ANY' in query["sql"]
        and (match := re.search(r"FOR (KEY SHARE|SHARE|NO KEY UPDATE|UPDATE)", query["sql"]))
    }
    assert len(modes) == 1
    mode = modes.pop()
    architecture = (Path(__file__).resolve().parents[2] / "docs/architecture.md").read_text()
    paragraph = (
        " ".join(architecture.split())
        .partition("assigning a team therefore holds the ")[2]
        .partition(" before the lock")[0]
    )
    # A guide which no longer specifies the mode also avoids giving the wrong one.
    if "FOR " in paragraph:
        assert mode in paragraph, f"Assignment issued {mode}. Architecture says {paragraph!r}."


def test_reading_help_agrees_with_a_late_signature_after_an_earlier_version_excused_the_reader(
    client, module_on, lead, director, team, tech, pdf
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    following = today + timedelta(days=2)
    document = new_document(lead, team)
    assign(lead, document, person=tech)
    first = release(lead, director, document, pdf, "1", today)
    second = release(
        lead, director, document, pdf, "2", today, effective=tomorrow, needs_reading=False
    )
    ack(tech, document, first)
    with at(tomorrow):
        third = release(
            lead, director, document, pdf, "3", tomorrow, effective=following, needs_reading=False
        )
        assert not ReadingRequest.objects.filter(person=tech, version=third).exists()
        ack(tech, document, second)
    with at(following):
        client.force_login(lead)
        report = client.get(reverse("documents:version-reading", args=[document.pk, third.pk]))
        assert report.status_code == 200
        assert not report.context["requests"]
        help_text = " ".join(report.context["page_documentation"]["good_to_know"])
    unqualified = "Someone who acknowledged that version later stays asked, and is listed."
    assert unqualified not in help_text, "Version 2 was signed later. Version 3 lists nobody."


def test_reactivated_target_is_eligible_from_the_saved_account_for_assignment_and_membership(
    module_on, lead, director, team, tech, pdf
):
    doc = new_document(lead, team)
    version = release(lead, director, doc, pdf, "1", services.laboratory_today())
    assign(lead, doc, team=team)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    inactive_copy = fresh(tech)
    tech.is_active = True
    tech.save(update_fields=["is_active"])
    assert not inactive_copy.is_active
    membership = add_member(actor=lead, team=team, user=inactive_copy)
    assignment, _ = assign(lead, doc, person=inactive_copy)
    assert membership.user_id == assignment.person_id == tech.pk
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1


def test_version_reading_selectors_docstring_matches_the_nonstaff_read_refusal(
    module_on, lead, director, team, pdf, no_role
):
    from django.core.exceptions import PermissionDenied

    from documents import reading_views

    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    with pytest.raises(PermissionDenied):
        reading_views._readable_version(no_role, document.pk, version.pk)
    description = " ".join(reading_views._readable_version.__doc__.split())
    assert "404 for everyone else" not in description, (
        "The selector documents a 404 for an account it refuses with 403."
    )


def test_reopened_team_can_be_assigned_using_its_previous_inactive_copy(
    module_on, lead, admin, team, tech, director, pdf
):
    from teams.services import update_team

    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    add_member(actor=lead, team=team, user=tech)
    inactive = update_team(
        actor=admin,
        team_id=team.pk,
        expected_revision=team.revision,
        is_active=False,
        reason="Rotation paused.",
    )
    update_team(
        actor=admin,
        team_id=team.pk,
        expected_revision=inactive.revision,
        is_active=True,
        reason="Rotation resumed.",
    )
    assert not inactive.is_active
    assignment, _ = assign(lead, document, team=inactive)
    assert assignment.team_id == team.pk
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1


def test_losing_one_of_two_laboratory_roles_preserves_membership_and_assignment_eligibility(
    module_on, lead, team, tech, agent, director, pdf
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign(lead, document, team=team)
    technical = tech.groups.get()
    tech.groups.add(agent.groups.get())
    tech.groups.remove(technical)
    add_member(actor=lead, team=team, user=tech)
    assign(lead, document, person=tech)
    assert ReadingRequest.objects.filter(version=version, person=tech).count() == 1
