"""The instructions a reader and supervisor see alongside a retained reading request."""

from datetime import timedelta

import pytest
from django.urls import reverse

from documents import services

from .test_reading_requests import ack, assign, release
from .test_reviews import at, new_document


@pytest.mark.django_db
def test_help_matches_the_list_when_the_old_version_was_signed_after_scheduling(
    client, module_on, lead, director, team, tech, pdf
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    document = new_document(lead, team)
    assign(lead, document, person=tech)
    old = release(lead, director, document, pdf, "1", today)
    upcoming = release(
        lead, director, document, pdf, "2", today, effective=tomorrow, needs_reading=False
    )
    ack(tech, document, old)
    with at(tomorrow):
        client.force_login(tech)
        personal = client.get(reverse("documents:to-read"))
        assert [row.version_id for row in personal.context["page_obj"]] == [upcoming.pk]
        client.force_login(lead)
        report = client.get(reverse("documents:version-reading", args=[document.pk, upcoming.pk]))
        assert [(row.person_id, row.status_label) for row in report.context["requests"]] == [
            (tech.pk, "Not yet acknowledged")
        ]

    # Each page's own Good to know text should agree with the row alongside it. The
    # outcome depends on whether the person had already signed when the new date was set.
    contradictions = []
    for page, unqualified in (
        (
            personal,
            "A version marked as needing no new reading is not listed when you acknowledged "
            "the version it replaces.",
        ),
        (
            report,
            "A version marked as needing no new reading does not ask people who acknowledged the "
            "version it replaces, so they are not listed here.",
        ),
    ):
        help_text = page.context["page_documentation"]
        if unqualified in help_text["good_to_know"]:
            contradictions.append(help_text["id"])
    assert not contradictions, f"Help says the retained request is absent: {contradictions}"
