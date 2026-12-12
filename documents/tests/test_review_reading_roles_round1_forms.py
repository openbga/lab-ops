"""Role assignment pages, including two browsers working from the same document revision."""

import re

import pytest
from django.test import Client

from accounts.roles import ROLE_LABELS
from core.models import AuditEvent
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest

from .test_reading_roles import assign_role, group_of
from .test_reading_roles_pages import url
from .test_review_reading_round1_access import AUDIENCES, build_audience
from .test_reviews import fresh, new_document

pytestmark = pytest.mark.django_db


def login_as(person):
    browser = Client()
    browser.force_login(person)
    return browser


def revision(page):
    assert page.status_code == 200
    return int(page.context["form"]["expected_revision"].value())


@pytest.mark.parametrize(("name", "kind", "capability", "level"), AUDIENCES)
def test_role_forms_and_reading_panel_by_audience(
    module_on, lead, team, make_user, portal, client, name, kind, capability, level
):
    document = new_document(lead, team, doc_type=kind)
    original, _ = assign_role(lead, document, "account_manager")
    visitor = build_audience(name, capability, make_user, portal, lead, document)
    if visitor:
        client.force_login(visitor)

    detail = url("detail", document.pk)
    assign = url("reading-assign", document.pk)
    remove = url("reading-remove", document.pk, original.pk)
    manager = level == "manager"
    sees_panel = manager or level == "approver"
    page = client.get(detail)
    if level in {"signed_out", "nonstaff"}:
        assert page.status_code == (302 if level == "signed_out" else 403)
    else:
        assert page.status_code == 200
        assert (b'id="reading-heading"' in page.content) == sees_panel
        assert (original.pk in [row.pk for row in page.context["assigned"]]) == sees_panel
        assert (remove.encode() in page.content) == manager
        assert (assign.encode() in page.content) == manager

    initial_revision = fresh(document).revision
    for path, fields in (
        (assign, {"role": "admin", "reason": "This role uses the documented procedure."}),
        (remove, {"reason": "Rotation ended."}),
    ):
        for method in ("get", "head", "post"):
            data = (
                {"expected_revision": fresh(document).revision, **fields}
                if method == "post"
                else {}
            )
            response = getattr(client, method)(path, data)
            expected = 403
            if manager:
                expected = 302 if method == "post" else 200
            elif level == "signed_out":
                expected = 302
            assert response.status_code == expected, (path, method)
            if expected == 302:
                if manager:
                    assert response.url == detail
                else:
                    assert "login" in response.url
            if method == "head":
                assert not response.content
            elif expected == 403:
                assert not response.context or "assigned" not in response.context

    assert ReadingAssignment.objects.filter(document=document, role="admin").exists() == manager
    assert (fresh(original).removed_at is not None) == manager
    assert fresh(document).revision == initial_revision + (2 if manager else 0)


def test_concurrent_forms_keep_the_role_and_refuse_the_second_assignment(
    module_on, lead, admin, team
):
    document = new_document(lead, team)
    path = url("reading-assign", document.pk)
    first, second = login_as(lead), login_as(admin)
    one = revision(first.get(path))
    two = revision(second.get(path))

    assert (
        second.post(
            path,
            {
                "reason": "This role uses the documented procedure.",
                "expected_revision": two,
                "role": "technical",
            },
        ).status_code
        == 302
    )
    stale = first.post(
        path,
        {
            "reason": "This role uses the documented procedure.",
            "expected_revision": one,
            "role": "technical",
        },
    )
    assert services.STALE in stale.context["form"].non_field_errors()
    assert stale.context["form"]["role"].value() == "technical"
    assert revision(stale) == fresh(document).revision == one + 1
    assert [(a.kind, a.name) for a in stale.context["assigned"]] == [
        ("role", ROLE_LABELS["technical"])
    ]

    duplicate = first.post(
        path,
        {
            "reason": "This role uses the documented procedure.",
            "expected_revision": revision(stale),
            "role": "technical",
        },
    )
    assert duplicate.context["form"].errors["role"] == [reading.ASSIGNED_ROLE]
    assert ReadingAssignment.objects.get(document=document).added_by == admin
    assert AuditEvent.objects.filter(action="document.reading_assigned").count() == 1


def test_reassigning_a_role_does_not_retarget_an_open_remove_form(module_on, lead, admin, team):
    document = new_document(lead, team)
    original, _ = assign_role(lead, document, "technical")
    path = url("reading-remove", document.pk, original.pk)
    first, second = login_as(lead), login_as(admin)
    drawn = revision(first.get(path))
    response = second.post(path, {"reason": "Original rotation ended.", "expected_revision": drawn})
    assert response.status_code == 302
    assign = url("reading-assign", document.pk)
    assert (
        second.post(
            assign,
            {
                "reason": "This role uses the documented procedure.",
                "role": "technical",
                "expected_revision": revision(second.get(assign)),
            },
        ).status_code
        == 302
    )

    stale = first.post(path, {"reason": "First browser reason.", "expected_revision": drawn})
    form = stale.context["form"]
    assert list(form.non_field_errors()) == [reading.ALREADY_REMOVED]
    assert form["reason"].value() == "First browser reason."
    assert stale.context["unavailable"] == reading.ALREADY_REMOVED
    assert revision(stale) == fresh(document).revision == drawn + 2
    assert fresh(original).removal_reason == "Original rotation ended."
    assert reading.active_assignments(document).get().pk != original.pk
    assert AuditEvent.objects.filter(action="document.reading_unassigned").count() == 1
    for method in ("get", "head"):
        assert getattr(first, method)(path).url == url("detail", document.pk)


@pytest.mark.parametrize("form_name", ["reading-assign", "reading-remove"])
def test_a_form_reopened_after_role_loss_shows_only_the_current_reading_panel(
    module_on, lead, admin, team, form_name
):
    document = new_document(lead, team)
    assignment, _ = assign_role(lead, document, "account_manager")
    args = (document.pk,) if form_name == "reading-assign" else (document.pk, assignment.pk)
    path = url(form_name, *args)
    first, second = login_as(lead), login_as(admin)
    drawn = revision(first.get(path))
    assign = url("reading-assign", document.pk)
    assert (
        second.post(
            assign,
            {
                "reason": "This role uses the documented procedure.",
                "expected_revision": revision(second.get(assign)),
                "role": "admin",
            },
        ).status_code
        == 302
    )
    lead.groups.set([group_of("technical")])

    stale = first.post(
        path, {"expected_revision": drawn, "reason": "Rotation ended.", "role": "account_manager"}
    )
    assert stale.status_code == 200
    assert stale.context["unavailable"] == services.MANAGE_REFUSAL
    # The help drawer lists every possible message, even on a successful form.
    (markup,) = (
        form
        for form in re.findall(rb"<form\b[^>]*>.*?</form>", stale.content, re.S)
        if b'name="expected_revision"' in form
    )
    assert list(stale.context["form"].non_field_errors()) == [services.MANAGE_REFUSAL]
    if form_name == "reading-assign":
        assert stale.context["assigned"] is None
        assert reading.ASSIGNED_ROLE.encode() not in markup
        assert b"Assigned now</" not in markup
    else:
        assert stale.context["assignment"] is None
        assert not stale.context["shows_name"]
        assert b"Assigned to</" not in markup
    assert fresh(assignment).removed_at is None
    assert reading.active_assignments(document).count() == 2
    assert not ReadingRequest.objects.exists()


def test_foreign_role_assignment_is_scoped_to_its_document_on_all_methods(module_on, lead, team):
    here = new_document(lead, team, number="SOP-FORM-HERE")
    other = new_document(lead, team, number="SOP-FORM-OTHER")
    elsewhere, _ = assign_role(lead, other, "technical")
    path = url("reading-remove", here.pk, elsewhere.pk)
    manager = login_as(lead)
    for method in ("get", "head", "post"):
        data = {"expected_revision": fresh(here).revision, "reason": "Rotation ended."}
        assert getattr(manager, method)(path, data if method == "post" else {}).status_code == 404
    assert fresh(elsewhere).removed_at is None
    assert not AuditEvent.objects.filter(action="document.reading_unassigned").exists()


def test_stale_role_removal_can_be_reviewed_and_applied_from_the_new_revision(
    module_on, lead, admin, team
):
    document = new_document(lead, team)
    original, _ = assign_role(lead, document, "technical")
    path = url("reading-remove", document.pk, original.pk)
    first, second = login_as(lead), login_as(admin)
    drawn = revision(first.get(path))
    assign = url("reading-assign", document.pk)
    assert (
        second.post(
            assign,
            {
                "reason": "This role uses the documented procedure.",
                "role": "client_services",
                "expected_revision": revision(second.get(assign)),
            },
        ).status_code
        == 302
    )
    reason = "Rotation moved."
    stale = first.post(path, {"expected_revision": drawn, "reason": reason})
    assert services.STALE in stale.context["form"].non_field_errors()
    assert stale.context["form"]["reason"].value() == reason
    assert revision(stale) == drawn + 1
    assert fresh(original).removed_at is None
    assert not AuditEvent.objects.filter(action="document.reading_unassigned").exists()
    saved = first.post(path, {"expected_revision": revision(stale), "reason": reason})
    assert saved.status_code == 302
    assert fresh(original).removal_reason == reason
    assert reading.active_assignments(document).get().role == "client_services"
