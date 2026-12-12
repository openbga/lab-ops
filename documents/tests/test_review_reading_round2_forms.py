"""Facts available to the final reader of an open form that could not be saved."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from documents import reading, services, views

from .test_flow import fresh, new_document, upload
from .test_reading_requests import assign, release, remove
from .test_reviews import approve, schedule, submit

pytestmark = pytest.mark.django_db


def ordinary_reader_at_redraw(monkeypatch, user):
    read = views.reading_account
    role, _ = Group.objects.get_or_create(name="technical")

    def read_current_account(request):
        user.groups.set([role])
        user.user_permissions.clear()
        return read(request)

    monkeypatch.setattr(views, "reading_account", read_current_account)


def test_removal_notice_respects_the_same_visibility_as_the_reading_panel(
    client, module_on, lead, admin, team, tech, monkeypatch
):
    doc = new_document(lead, team)
    assignment, _ = assign(lead, doc, person=tech)
    address = reverse("documents:reading-remove", args=[doc.pk, assignment.pk])
    client.force_login(lead)
    opened = client.get(address)
    assert opened.context["shows_name"]
    revision = opened.context["form"]["expected_revision"].value()
    remove(admin, doc, assignment)
    ordinary_reader_at_redraw(monkeypatch, lead)
    response = client.post(address, {"expected_revision": revision, "reason": "Rotation ended."})
    assert response.status_code == 200
    assert not response.context["shows_name"]
    errors = list(response.context["form"].non_field_errors())
    assert reading.ALREADY_REMOVED not in errors, f"Reading panel hidden. Form errors: {errors}"


@pytest.mark.parametrize(
    "route", ["edit", "retire", "review-period", "version-add", "reading-assign"]
)
def test_document_form_redraw_leaves_out_new_draft_and_roster_details(
    client, module_on, lead, admin, team, tech, director, pdf, monkeypatch, route
):
    doc = new_document(lead, team)
    release(lead, director, doc, pdf, "1", services.laboratory_today())
    address = reverse(f"documents:{route}", args=[doc.pk])
    client.force_login(lead)
    opened = client.get(address)
    assert opened.status_code == 200
    revision = opened.context["form"]["expected_revision"].value()
    tech.first_name, tech.last_name = "Roster", "RoundTwo"
    tech.save(update_fields=["first_name", "last_name"])
    assign(admin, doc, person=tech)
    upload(admin, doc, pdf, label="PRIVATE-DRAFT")
    before = fresh(doc).revision
    ordinary_reader_at_redraw(monkeypatch, lead)
    response = client.post(address, {"expected_revision": revision})
    assert response.status_code == 200
    assert b"Roster RoundTwo" not in response.content and b"PRIVATE-DRAFT" not in response.content
    assert fresh(doc).revision == before


@pytest.mark.parametrize(
    "route",
    [
        "version-submit",
        "version-approve",
        "version-return",
        "version-withdraw",
        "version-schedule",
        "version-review",
    ],
)
def test_version_action_checks_read_access_before_redrawing_the_form(
    client, module_on, lead, admin, team, director, pdf, route, monkeypatch
):
    doc = new_document(lead, team)
    version = upload(lead, doc, pdf)
    if route in {"version-approve", "version-return", "version-schedule", "version-review"}:
        submit(lead, doc, version)
    if route in {"version-schedule", "version-review"}:
        approve(director, doc, version)
    if route == "version-review":
        schedule(lead, doc, version, services.laboratory_today())

    viewer = director if route in {"version-approve", "version-return", "version-review"} else lead
    address = reverse(f"documents:{route}", args=[doc.pk, version.pk])
    client.force_login(viewer)
    opened = client.get(address)
    assert opened.status_code == 200
    revision = opened.context["form"]["expected_revision"].value()
    services.edit_document(
        actor=admin,
        document=doc,
        title="Revised title",
        owner_team=team,
        expected_revision=revision,
        reason="Correct the details of the synthetic document.",
    )
    ordinary_reader_at_redraw(monkeypatch, viewer)
    response = client.post(address, {"expected_revision": revision})
    assert response.status_code == 404
    assert version.sha256.encode() not in response.content
    assert fresh(doc).revision == revision + 1


@pytest.mark.parametrize("field", ["person", "team"])
def test_duplicate_choice_errors_respect_the_redrawn_rosters_visibility(
    client, module_on, lead, team, tech, field, monkeypatch
):
    document = new_document(lead, team)
    target = tech if field == "person" else team
    assign(lead, document, **{field: target})
    client.force_login(lead)
    address = reverse("documents:reading-assign", args=[document.pk])
    opened = client.get(address)
    assert opened.context["assigned"]
    revision = opened.context["form"]["expected_revision"].value()
    ordinary_reader_at_redraw(monkeypatch, lead)
    response = client.post(address, {"expected_revision": revision, field: target.pk})
    assert response.context["assigned"] is None
    form = response.context["form"]
    assert services.MANAGE_REFUSAL in form.non_field_errors()
    errors = list(form.errors.get(field, []))
    duplicate = reading.ASSIGNED_PERSON if field == "person" else reading.ASSIGNED_TEAM
    assert duplicate not in errors, f"Reading panel hidden. Choice errors: {errors}"
