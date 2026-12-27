"""The client's register, authorized dialogs and step-level validation."""

from datetime import timedelta

import pytest
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from checklists.onboarding import services
from checklists.onboarding.models import OnboardingRun
from clients.models import Client
from documents.services import laboratory_today
from region_access.models import RegionGrant, RegionPolicy
from tests.page_helpers import table_body

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

TITLE = "Set up dispatch"
STEPS = ["Confirm the courier schedule", "Review portal accounts"]


def url(name, *args):
    return reverse(f"checklists:onboarding-{name}", args=args)


@pytest.fixture
def manager(make_user):
    return make_user("dispatch", "client_services")


@pytest.fixture
def organization():
    return Client.objects.create(name="Example dispatch")


def fields(organization, tech):
    return {
        "title": TITLE,
        "purpose": "setup",
        "labels": "\r\n".join(STEPS),
        "assignee": tech.pk,
        "due_on": laboratory_today() - timedelta(days=1),
        "expected_revision": organization.revision,
    }


@pytest.fixture
def run(manager, organization, tech):
    return services.start(
        actor=manager,
        client=organization,
        **(fields(organization, tech) | {"labels": STEPS, "assignee": tech}),
    )


def test_start_dialog_and_filtered_register(client, manager, organization, tech):
    client.force_login(manager)
    register = url("list", organization.pk)
    start = url("start", organization.pk)
    empty = client.get(register)
    assertContains(empty, "No onboarding checklists to show")
    assertContains(empty, start)
    assertContains(client.get(start), organization.name)
    data = fields(organization, tech)
    invalid = client.post(start, data | {"labels": "Cover\nCOVER"})
    assert "labels" in invalid.context["form"].errors
    for value in (TITLE, "COVER", tech.username):
        assertContains(invalid, value)
    assert not OnboardingRun.objects.exists()
    saved = client.post(start, data, headers={"X-VR-Form": "1"})
    run = OnboardingRun.objects.get()
    assert saved.status_code == 204 and saved["HX-Redirect"] == url("detail", run.pk)
    assert list(run.steps.values_list("label", flat=True)) == STEPS

    other = Client.objects.create(name="Other dispatch")
    assert client.post(url("start", other.pk), data | {"title": "Other work"}).status_code == 302
    for params in (
        {},
        {"q": run.number.lower()},
        {"q": "dispatch", "purpose": "setup", "status": "open", "sort": "due"},
    ):
        page = client.get(register, params)
        assert list(page.context["page_obj"]) == [run]
        assertContains(page, "Overdue 1 d")
        assertContains(page, url("detail", run.pk))
    assertContains(client.get(register, {"purpose": "change"}), "No checklists match these filters")
    assertContains(client.get(register, {"status": "mistyped"}), "These filters cannot be applied")
    foreign = OnboardingRun.objects.get(client=other).steps.first()
    for action in ("record", "assign"):
        path = url(action, run.pk, foreign.pk)
        assert client.get(path).status_code == client.post(path).status_code == 404


def test_step_access_reassignment_correction_and_finish(client, run, manager, tech, lead):
    first, second = run.steps.all()
    detail = url("detail", run.pk)
    assign = url("assign", run.pk, first.pk)
    record = url("record", run.pk, first.pk)
    finish = url("finish", run.pk)
    client.force_login(manager)
    assertContains(client.get(assign), tech.username)
    assertContains(client.post(finish, {"expected_revision": 1}), "Action unavailable")
    change = {"assignee": lead.pk, "due_on": laboratory_today(), "expected_revision": 1}
    assert "reason" in client.post(assign, change).context["form"].errors
    reason = "Cover for the dispatch desk."
    assertRedirects(client.post(assign, change | {"reason": reason}), detail)

    client.force_login(tech)
    page = client.get(detail)
    assert "no-store" in page["Cache-Control"]
    for text in (lead.username, reason, "Due today", *STEPS):
        assertContains(page, text)
    for path in (record, assign, finish, url("cancel", run.pk), url("start", run.client_id)):
        assertNotContains(page, f'href="{path}"')
        assert client.get(path).status_code == client.post(path).status_code == 403
    own = url("record", run.pk, second.pk)
    assertContains(page, own)
    result = {"outcome": "na", "expected_revision": 2}
    assert "comment" in client.post(own, result).context["form"].errors
    comment = "The client requested no accounts."
    assertRedirects(client.post(own, result | {"comment": comment}), detail)
    assertContains(client.get(own), comment)
    correction = {"outcome": "done", "expected_revision": 3}
    assert "reason" in client.post(own, correction).context["form"].errors
    why = "An account was already in place."
    assertRedirects(client.post(own, correction | {"reason": why}), detail)
    assertContains(client.get(detail), why)
    assertContains(
        client.get(reverse("record_history:detail", args=["client_onboarding", run.pk])), comment
    )

    client.force_login(manager)
    assertContains(client.get(url("assign", run.pk, second.pk)), "Action unavailable")
    assertRedirects(client.post(record, {"outcome": "done", "expected_revision": 4}), detail)
    assertContains(client.get(detail), finish)
    assertContains(client.get(finish), "Review results")
    assertRedirects(client.post(finish, {"expected_revision": 5}), detail)
    closed = client.get(detail)
    assertContains(closed, "Finished")
    for path in (assign, record, own, finish, url("cancel", run.pk)):
        assertNotContains(closed, f'href="{path}"')
        assertContains(client.post(path, {"expected_revision": 6}), "Action unavailable")


def test_inactive_client_preserves_work_and_cancellation(client, run, manager, tech):
    client.force_login(manager)
    organization = run.client
    organization.is_active = False
    organization.save()
    start = url("start", organization.pk)
    register = url("list", organization.pk)
    assertNotContains(client.get(register), f'href="{start}"')
    refused = client.post(start, fields(organization, tech))
    assertContains(refused, "Action unavailable")
    assertContains(refused, STEPS[0])
    assertNotContains(refused, ">Start checklist</button>")
    detail = url("detail", run.pk)
    assertContains(client.get(detail), "Inactive client")
    cancel = url("cancel", run.pk)
    data = {"expected_revision": 1}
    assert "reason" in client.post(cancel, data).context["form"].errors
    reason = "The organization no longer needs dispatch."
    assertRedirects(client.post(cancel, data | {"reason": reason}), detail)
    assertContains(client.get(detail), reason)
    page = client.get(register, {"status": "cancelled"})
    assert page.status_code == 200
    assert list(page.context["page_obj"]) == [run]
    rows = table_body(page.text)
    assert "Overdue" not in rows


def test_assignee_lookup_and_post_share_scope(client, manager, organization, tech, make_user):
    lookup = reverse("lookup", args=["onboarding-assignees"])
    start = url("start", organization.pk)
    inactive = make_user("candidate-inactive", "technical", is_active=False)
    portal = make_user("candidate-client", "admin", client=organization)
    eligible = [make_user(f"candidate-{n:02}", "technical") for n in range(21)]
    query = {"client": organization.pk, "q": "candidate"}
    client.force_login(manager)
    assertContains(client.get(start), f'data-vr-lookup="{lookup}?client={organization.pk}"')
    for bad in ({}, {"client": "invalid"}):
        assert client.get(lookup, bad).status_code == 404
    first = client.get(lookup, query).json()
    second = client.get(lookup, query | {"page": 2}).json()
    assert first["more"] and not second["more"]
    assert {item["value"] for item in first["results"] + second["results"]} == {
        str(user.pk) for user in eligible
    }
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(user=manager, region=None, granted_by=manager)
    assert not client.get(lookup, query).json()["results"]
    for person in (eligible[0], inactive, portal):
        invalid = client.post(start, fields(organization, person))
        assert "assignee" in invalid.context["form"].errors
        assertNotContains(invalid, person.username)
    for actor in (portal, tech):
        client.force_login(actor)
        assert client.get(lookup, query).status_code == 403


def test_switch_hides_every_route(client, manager, run, module_on):
    client.force_login(manager)
    module_on.is_enabled = False
    module_on.save()
    step = run.steps.first()
    for path in (
        url("list", run.client_id),
        url("start", run.client_id),
        url("detail", run.pk),
        url("assign", run.pk, step.pk),
        url("record", run.pk, step.pk),
        url("finish", run.pk),
        url("cancel", run.pk),
    ):
        assert client.get(path).status_code == client.post(path).status_code == 404
    lookup = reverse("lookup", args=["onboarding-assignees"])
    assert client.get(lookup, {"client": run.client_id}).status_code == 404


def test_pending_step_changed_while_result_dialog_was_open(client, manager, tech, run):
    step = run.steps.first()
    client.force_login(tech)
    path = url("record", run.pk, step.pk)
    form = client.get(path).context["form"]
    assert "reason" not in form.fields
    services.record(actor=manager, run=run, step=step, outcome="done", expected_revision=1)
    data = {
        "expected_revision": form.initial["expected_revision"],
        "outcome": "na",
        "comment": "The client collects directly.",
    }
    stale = client.post(path, data)
    assertContains(stale, "This record changed after you opened it.")
    assertContains(stale, data["comment"])
    step.refresh_from_db()
    assert step.recorded_by == manager and step.outcome == "done"
