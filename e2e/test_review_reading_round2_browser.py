"""Direct-page Cancel and the documented native team picker in a scriptless browser."""

from urllib.parse import urlsplit

import pytest
from helpers import field, sign_in
from playwright.sync_api import expect
from test_review_reading_round1_browser import address, document

from documents.models import Document, ReadingRequest
from teams.models import Team

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "scripts",
    [
        pytest.param(True, id="with-script"),
        pytest.param(
            False,
            id="without-script",
            marks=pytest.mark.browser_context_args(java_script_enabled=False),
        ),
    ],
)
def test_cancel_on_the_acknowledgement_page_returns_to_the_personal_list(page, demo, scripts):
    doc = document()
    version = doc.versions.get(label="2")
    sign_in(page, "demo_client_services", demo.password)
    page.goto(address("acknowledge", doc, version))
    expect(page.get_by_role("heading", name="Acknowledge version 2")).to_be_visible()
    page.get_by_role("link", name="Cancel", exact=True).click()
    expect(
        page.get_by_role("navigation", name="Controlled documents lists").get_by_role(
            "link", name="To read"
        )
    ).to_have_attribute("aria-current", "page")
    assert urlsplit(page.url).path == address("to-read")
    assert (
        ReadingRequest.objects.get(
            version=version, person__username="demo_client_services"
        ).sign_off_id
        is None
    )


@pytest.mark.browser_context_args(java_script_enabled=False)
def test_scriptless_team_assignment_reaches_the_people_named_by_the_team(page, demo):
    doc = Document.objects.get(number="FRM-SR-004")
    version = doc.versions.get(label="1")
    requests = ReadingRequest.objects.filter(version=version)
    before = set(requests.values_list("person_id", flat=True))
    team = Team.objects.get(slug="technical")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(address("reading-assign", doc))
    expect(page.get_by_role("heading", level=1, name="Assign for reading")).to_be_visible()
    expect(page.get_by_label("Person", exact=True)).to_be_visible()
    page.get_by_label("Team", exact=True).select_option(str(team.pk))
    field(page, "Reason").fill("The technical team needs the new desk form.")
    page.get_by_role("button", name="Assign", exact=True).click()
    expect(page.get_by_role("region", name="Reading", exact=True)).to_contain_text(team.name)
    assert doc.reading_assignments.filter(team=team, removed_at__isnull=True).exists()
    people = set(team.memberships.values_list("user_id", flat=True))
    assert people - before
    assert (
        set(ReadingRequest.objects.filter(version=version).values_list("person_id", flat=True))
        == before | people
    )
