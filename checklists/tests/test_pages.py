"""Browser routes for schedule owners, assigned staff and fresh run signatures."""

from datetime import timedelta

import pytest
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from checklists import schedule, services, signing
from checklists.models import ChecklistTemplate
from clients.models import Client
from core import signing_policy
from core.models import AuditEvent, LabModule
from documents.services import create_document, laboratory_today
from documents.tests.conftest import PASSWORD, signed_submission
from region_access.models import RegionPolicy
from teams.models import Team, TeamMembership

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

TITLE = "Dispatch desk opening"
ITEMS = ["Confirm cover for the desk", "Check the callback queue"]
COMMENT = "No cover for the afternoon."
REASON = "The rota included a second page."


def url(name, *args):
    return reverse(f"checklists:{name}", args=args)


def lookup(name):
    return reverse("lookup", args=[f"checklist-{name}"])


@pytest.fixture
def team():
    return Team.objects.create(name="Dispatch", slug="dispatch")


@pytest.fixture
def run(lead, tech):
    template = services.create(
        actor=lead,
        title=TITLE,
        items=ITEMS,
        frequency="daily",
        first_due_on=laboratory_today(),
        person=tech,
    )
    schedule.generate_runs()
    return template.runs.get()


def fields(**extra):
    return {
        "title": TITLE,
        "items": "\r\n".join(ITEMS),
        "frequency": "weekly",
        "first_due_on": laboratory_today() - timedelta(days=1),
        **extra,
    }


def test_manager_creates_retires_and_cancels_separately(client, lead, tech, team):
    client.force_login(lead)
    assertContains(client.get(url("list")), url("templates"))
    assertContains(client.get(url("templates")), url("create"))
    assertContains(client.get(url("create")), lookup("people"))
    for attrs in ({}, {"person": tech.pk, "team": team.pk}):
        response = client.post(url("create"), fields(**attrs))
        assert "person" in response.context["form"].errors
        assertContains(response, ITEMS[1])
    invalid = client.post(url("create"), fields(person=tech.pk, items="Cover\nCOVER"))
    assert "items" in invalid.context["form"].errors
    assertContains(invalid, tech.username)
    assert not ChecklistTemplate.objects.exists()

    saved = client.post(url("create"), fields(person=tech.pk), headers={"X-VR-Form": "1"})
    template = ChecklistTemplate.objects.get()
    detail = url("template", template.pk)
    assert saved.status_code == 204 and saved["HX-Redirect"] == detail
    assert template.items == ITEMS
    assertContains(client.get(detail), "No runs yet")
    schedule.generate_runs()
    run = template.runs.get()
    assertContains(client.get(detail), run.number)
    assertContains(client.get(url("list")), "Overdue 1 d")
    retire = url("retire", template.pk)
    assertContains(client.get(retire), "Reason for retiring")
    assert "reason" in client.post(retire, {"expected_revision": 1}).context["form"].errors
    data = {"expected_revision": 1, "reason": "Replaced the schedule."}
    assertRedirects(client.post(retire, data), detail)
    assertContains(client.get(detail), data["reason"])
    assertNotContains(client.get(detail), retire)
    register = url("templates")
    assert not client.get(register, {"status": "active"}).context["page_obj"]
    filtered = client.get(
        register, {"q": template.number, "status": "retired", "frequency": "weekly"}
    )
    assert list(filtered.context["page_obj"]) == [template]

    cancel = url("cancel", run.pk)
    assertContains(client.get(cancel), "Reason for cancelling")
    assertRedirects(client.post(cancel, data), url("detail", run.pk))
    assertContains(client.get(url("detail", run.pk)), data["reason"])
    assertNotContains(client.get(url("list")), "Overdue 1 d")
    blocked = client.post(url("result", run.pk, 1), {"expected_revision": 2, "outcome": "done"})
    assertContains(blocked, "Action unavailable")
    assert not run.results.exists()


def test_results_corrections_and_fresh_signature(client, run, tech):
    tech.set_password(PASSWORD)
    tech.save(update_fields=["password"])
    client.force_login(tech)
    detail = url("detail", run.pk)
    sign = url("sign", run.pk)
    first = url("result", run.pk, 1)
    second = url("result", run.pk, 2)
    assertContains(client.get(first), ITEMS[0])
    assertNotContains(client.get(detail), f'href="{sign}"')
    assertNotContains(client.get(sign), 'name="confirm_password"')
    data = {"outcome": "failed", "expected_revision": 1}
    assert "comment" in client.post(first, data).context["form"].errors
    assertRedirects(client.post(first, data | {"comment": COMMENT}), detail)
    stale = client.post(second, data | {"comment": "The queue is unavailable."})
    assertContains(stale, "The queue is unavailable.")
    assert stale.context["form"].non_field_errors()
    assertContains(client.get(first), COMMENT)
    correction = {"expected_revision": 2, "outcome": "done"}
    assert "reason" in client.post(first, correction).context["form"].errors
    assertRedirects(client.post(first, correction | {"reason": REASON}), detail)
    corrected = client.get(detail)
    assertContains(corrected, REASON)
    assertContains(corrected, "Item 1 corrected · Done")
    assertContains(corrected, "Item 1 recorded · Failed")
    assert run.results.count() == 2
    assertRedirects(
        client.post(second, data | {"expected_revision": 3, "comment": COMMENT}), detail
    )
    assertContains(client.get(detail), sign)
    page = client.get(sign)
    for text in [signing.INTENT, tech.username, *ITEMS, COMMENT, "Failed", "Done"]:
        assertContains(page, text)
    submission = signed_submission(page)
    for key in ("shown_digest", "history_boundary"):
        stale = client.post(sign, submission | {key: "0" * 64})
        assert stale.context["form"].errors
        assertNotContains(stale, PASSWORD)
        assertContains(stale, submission[key])
    wrong = client.post(sign, submission | {"confirm_password": "incorrect-example"})
    assertContains(wrong, "Incorrect password.")
    assertNotContains(wrong, "incorrect-example")
    assert AuditEvent.objects.filter(action="signing.refused", actor=tech).count() == 3
    assertRedirects(client.post(sign, submission), detail)
    run.refresh_from_db()
    assert signing.intact(run)
    page = client.get(detail)
    assertContains(page, "Matches what was signed")
    assertContains(page, "Reviewed")
    assertContains(page, url("ticket", run.pk, run.results.get(position=2).pk))
    for path in (first, second, sign):
        assertNotContains(page, f'href="{path}"')
    assertContains(client.post(sign, submission), "Action unavailable")
    assertNotContains(client.get(first), ">Save correction</button>")


def test_live_team_scope_and_list_filters(client, lead, tech, team, run):
    template = services.create(
        actor=lead,
        title="Evening handover",
        items=ITEMS,
        frequency="daily",
        first_due_on=laboratory_today(),
        team=team,
        laboratory=team.laboratory,
    )
    schedule.generate_runs()
    assigned = template.runs.get()
    client.force_login(tech)
    assertNotContains(client.get(url("list")), template.title)
    membership = TeamMembership.objects.create(team=team, user=tech)
    for query in (
        {"q": assigned.number.lower()},
        {"q": "Evening"},
        {"laboratory": team.laboratory_id},
    ):
        page = client.get(url("list"), query)
        assert list(page.context["page_obj"]) == [assigned]
        assertNotContains(page, f'href="{url("templates")}"')
    invalid = client.get(url("list"), {"status": "other"})
    assertContains(invalid, "These filters cannot be applied")
    assert not invalid.context["page_obj"]
    page = client.get(url("detail", assigned.pk))
    assert "no-store" in page["Cache-Control"]
    assertContains(page, team.name)
    assertNotContains(page, url("template", template.pk))
    membership.delete()
    assert client.get(url("detail", assigned.pk)).status_code == 404
    for path in (
        url("result", assigned.pk, 1),
        url("sign", assigned.pk),
    ):
        assert client.get(path).status_code == client.post(path).status_code == 404
    for path in (
        url("templates"),
        url("template", template.pk),
        url("retire", template.pk),
        url("create"),
        url("cancel", run.pk),
    ):
        assert client.get(path).status_code == 403
    client.force_login(lead)
    RegionPolicy.objects.create(is_enabled=True)
    assertNotContains(client.get(url("list")), run.number)
    assert client.get(url("templates")).status_code == 403


def test_picker_scope_paging_and_disabled_pages(
    client, lead, tech, make_user, team, module_on, run
):
    client.force_login(lead)
    eligible = [make_user(f"candidate-{n:02}", "technical") for n in range(21)]
    inactive = make_user("candidate-away", "technical", is_active=False)
    portal = make_user(
        "candidate-client", "admin", client=Client.objects.create(name="Example desk")
    )
    first = client.get(lookup("people"), {"q": "candidate"}).json()
    second = client.get(lookup("people"), {"q": "candidate", "page": 2}).json()
    assert first["more"] and not second["more"]
    assert {item["value"] for item in first["results"] + second["results"]} == {
        str(user.pk) for user in eligible
    }
    for person in (inactive, portal):
        invalid = client.post(url("create"), fields(person=person.pk))
        assert "person" in invalid.context["form"].errors
    retired = Team.objects.create(name="Dispatch archive", slug="dispatch-archive", is_active=False)
    teams = client.get(lookup("teams"), {"q": "Dispatch"}).json()
    assert teams["results"] == [{"text": team.name, "value": str(team.pk)}]
    assert "team" in client.post(url("create"), fields(team=retired.pk)).context["form"].errors
    assert client.get(lookup("documents")).status_code == 404
    for actor in (portal, tech):
        client.force_login(actor)
        for name in ("people", "teams", "documents"):
            assert client.get(lookup(name)).status_code == 403
        if actor == portal:
            assert client.get(url("list")).status_code == 403
    module_on.is_enabled = False
    module_on.save()
    client.force_login(lead)
    for path in (
        url("list"),
        url("templates"),
        url("create"),
        url("detail", run.pk),
        url("result", run.pk, 1),
        url("sign", run.pk),
        url("cancel", run.pk),
        url("template", run.template_id),
        url("retire", run.template_id),
    ):
        assert client.get(path).status_code == client.post(path).status_code == 404
    assert client.get(lookup("people")).status_code == 404


def test_document_link_tracks_its_own_switch(client, lead, team, tech):
    module = LabModule.objects.create(key="documents", is_enabled=True)
    document = create_document(
        actor=lead, title="Dispatch rota", number="DOC-123", doc_type="policy", owner_team=team
    )
    client.force_login(lead)
    assertContains(client.get(url("create")), lookup("documents"))
    choices = client.get(lookup("documents"), {"q": "rota"}).json()
    assert choices["results"][0]["value"] == str(document.pk)
    data = fields(person=tech.pk, document=document.pk)
    saved = client.post(url("create"), data)
    schedule.generate_runs()
    template = ChecklistTemplate.objects.get()
    assert saved.url == url("template", template.pk)
    link = reverse("documents:detail", args=[document.pk])
    assertContains(client.get(saved.url), link)
    client.force_login(tech)
    detail = url("detail", template.runs.get().pk)
    assertContains(client.get(detail), link)
    module.is_enabled = False
    module.save()
    assertNotContains(client.get(detail), document.number)
    client.force_login(lead)
    assertNotContains(client.get(saved.url), link)
    assertNotContains(client.get(url("create")), lookup("documents"))
    assert client.post(url("create"), data).context["form"].non_field_errors()
    assert ChecklistTemplate.objects.count() == 1


def test_independence_change_replaces_signing_form_with_a_notice(client, run, tech, lead, admin):
    client.force_login(tech)
    for position in (1, 2):
        page = client.post(
            url("result", run.pk, position), {"outcome": "done", "expected_revision": position}
        )
        assert page.status_code == 302
    detail = url("detail", run.pk)
    path = url("sign", run.pk)
    submission = signed_submission(client.get(path))
    signing_policy.save_policy(
        actor=admin,
        expected_revision=0,
        new=signing_policy.values(signing_policy.policy()) | {"independent_kinds": [signing.KIND]},
        reason="A second staff member must review the results.",
    )
    blocked = client.post(path, submission)
    assertContains(blocked, "Action unavailable")
    assertNotContains(blocked, 'name="confirm_password"')
    assertNotContains(blocked, PASSWORD)
    assertContains(client.get(detail), "Independent signature required")
    client.force_login(lead)
    assertContains(client.get(detail), f'href="{path}"')
    assertContains(client.get(path), 'name="confirm_password"')
