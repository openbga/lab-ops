"""The Definitions sheet and its operator help on the same rendered dashboard."""

from datetime import UTC, datetime
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from desk.story import happened_at
from desk.tests.test_story import seed

pytestmark = pytest.mark.django_db


def records_at_link(client, row):
    response = client.get(row.url)
    assert response.status_code == 200
    records = response.context["page_obj"].paginator
    assert records.count == row.count
    return list(records.object_list)


def test_definitions_reports_only_the_oldest_values_there_are(client, settings, monkeypatch):
    settings.TIME_ZONE = "America/New_York"
    moment = datetime(2026, 12, 9, 8, tzinfo=UTC)
    seed(monkeypatch, moment)
    client.force_login(User.objects.get(username="demo_client_services"))
    with happened_at(moment), timezone.override("Asia/Tokyo"):
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        rows = {row.row.key: row for row in response.context["queues"]}
        requests_to_read = records_at_link(client, rows["to-read"])
        unassigned = records_at_link(client, rows["unassigned"])

    help_content = response.context["page_documentation"]
    task = next(
        task for task in help_content["tasks"] if task["title"] == "Check what a row counts"
    )
    assert any("where the row has one" in step for step in task["steps"])
    actions = next(s for s in help_content["sections"] if s["title"] == "Actions and sections")
    guidance = next(
        item["description"] for item in actions["items"] if item["label"] == "Definitions"
    )
    assert "for a row that has an oldest item" in guidance
    assert (
        "A row with no oldest (organizations, or a row at zero) has its definition alone"
        in guidance
    )

    body = response.text.split('<dl class="vr-dashboard-definitions">', 1)[1]
    facts = ElementTree.fromstring("<dl>" + body.split("</dl>", 1)[0] + "</dl>")
    definitions = {entry.findtext("dt"): entry.find("dd") for entry in facts}
    assert set(definitions) == {row.label for row in rows.values()}

    # The day the reading was requested stays a date. The clock time on a ticket names its zone.
    day_asked = min(request.asked_on for request in requests_to_read).isoformat()
    reading_time = definitions[rows["to-read"].label].find("time")
    assert (reading_time.text, reading_time.get("datetime")) == (day_asked, day_asked)

    oldest_ticket = min(ticket.created_at for ticket in unassigned)
    local = oldest_ticket.astimezone(ZoneInfo(settings.TIME_ZONE))
    ticket_time = definitions[rows["unassigned"].label].find("time")
    assert ticket_time.text == f"{local:%Y-%m-%d %H:%M} {local.tzname()}"
    assert datetime.fromisoformat(ticket_time.get("datetime")) == oldest_ticket

    contacts = rows["no-contact"]
    empty = [row for row in rows.values() if row.count == 0]
    assert contacts.count > 0 and empty
    for row in [contacts, *empty]:
        detail = definitions[row.label]
        assert detail.find("time") is None
        assert "".join(detail.itertext()).strip() == row.definition
