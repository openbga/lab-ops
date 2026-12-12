"""Count actual reading requests through assignment, replacement, acknowledgement and removal."""

from datetime import timedelta

import pytest
from django.urls import reverse

from documents import services
from documents.tests.test_reading_requests import ack, assign, release, remove
from documents.tests.test_reviews import at, new_document


@pytest.mark.django_db
def test_to_read_counts_only_requests_still_waiting_for_this_reader(
    client, module_on, lead, director, team, pdf, tech, agent
):
    today = services.laboratory_today()
    earlier = today - timedelta(days=10)
    yesterday = today - timedelta(days=1)
    with at(earlier):
        first = new_document(lead, team, number="SOP-FIRST")
        second = new_document(lead, team, number="SOP-SECOND")
        assign(lead, first, person=tech)
        assign(lead, first, person=agent)
        second_assignment, _ = assign(lead, second, person=tech)
        old = release(lead, director, first, pdf, "First", earlier)
        second_live = release(lead, director, second, pdf, "Effective", earlier)
    with at(yesterday):
        first_live = release(lead, director, first, pdf, "Second", yesterday)
        ack(agent, first, first_live)
    release(lead, director, first, pdf, "Future", today, effective=today + timedelta(days=3))

    def check_dashboard(expected):
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        row = next(item for item in response.context["queues"] if item.row.key == "due")
        oldest = expected[0][1] if expected else None
        assert (row.count, row.oldest_at) == (len(expected), oldest)
        [part] = row.parts
        assert (part["key"], part["count"]) == ("overdue", 0)
        assert client.get(part["url"]).context["items"] == []

        requests = client.get(reverse("documents:to-read"))
        assert requests.status_code == 200
        waiting = list(requests.context["page_obj"])
        assert [record.version_id for record in waiting] == [version.pk for version, _ in expected]

        listed = client.get(row.url)
        assert listed.status_code == 200
        assert [
            (item["kind"], item["identity"], item["deadline"], item["url"])
            for item in listed.context["items"]
        ] == [
            (
                "document-reading",
                str(record.pk),
                asked_on,
                reverse("documents:detail", args=[version.document_id]),
            )
            for record, (version, asked_on) in zip(waiting, expected, strict=True)
        ]

    def list_view(**params):
        response = client.get(reverse("documents:to-read"), params)
        assert response.status_code == 200
        return [record.version_id for record in response.context["page_obj"]]

    client.force_login(tech)
    check_dashboard([(second_live, earlier), (first_live, yesterday)])
    assert list_view(show="lapsed") == [old.pk]
    assert list_view(q="sop-first", sort="-asked", per_page=50) == [first_live.pk]
    assert list_view(show="unknown") == []

    ack(tech, first, first_live)
    check_dashboard([(second_live, earlier)])
    assert list_view(show="acknowledged") == [first_live.pk]
    remove(lead, second, second_assignment)
    check_dashboard([])
    assert list_view(show="lapsed") == [old.pk]

    client.force_login(agent)
    check_dashboard([])
    assert list_view(show="acknowledged") == [first_live.pk]
