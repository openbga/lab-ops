"""The examples promised to the demonstration accounts and the Dashboard help."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

from accounts.models import User
from desk.tests.test_story import MY_WORK_ACCOUNTS, seed

pytestmark = pytest.mark.django_db

ORDINARY_ROWS = {
    "my-open",
    "waiting-for-answer",
    "unassigned",
    "complaints-undecided",
    "no-contact",
    "corrective-actions",
    "capa-actions",
    "to-read",
    "findings-overdue",
    "my-overdue-software-reviews",
    "my-upcoming-software-reviews",
    "waiting-on-client",
}


@pytest.mark.parametrize(
    "reset",
    [datetime(2026, 3, 8, 8, tzinfo=UTC), datetime(2026, 11, 1, 8, tzinfo=UTC)],
    ids=["spring-clock-change", "autumn-clock-change"],
)
def test_demonstration_accounts_can_open_work_for_every_promised_row(monkeypatch, reset):
    seed(monkeypatch, reset)
    accounts = {}
    for name in (*MY_WORK_ACCOUNTS, "demo_supervisor"):
        visitor = Client()
        visitor.force_login(User.objects.get(username=name))
        accounts[name] = visitor

    # Use the actual module switches and follow links at reset and just before the next reset.
    for moment in (reset, reset + timedelta(hours=23, minutes=59)):
        with patch("django.utils.timezone.now", return_value=moment):
            examples = {}
            for name, visitor in accounts.items():
                response = visitor.get(reverse("dashboard"))
                assert response.status_code == 200
                rows = {row.row.key: row for row in response.context["queues"]}
                assert all(not row.failed for row in rows.values())
                if name == "demo_supervisor":
                    review = rows["complaints-review"]
                    assert review.count > 0
                    result = visitor.get(review.url)
                    assert result.status_code == 200
                    complaints = result.context["page_obj"]
                    assert complaints.paginator.count == review.count
                    assert all(
                        ticket.is_complaint and ticket.complaint_review.decision
                        for ticket in complaints
                    )
                else:
                    assert "complaints-review" not in rows
                    for row in rows.values():
                        if row.count:
                            examples.setdefault(row.row.key, (visitor, row))

            assert set(examples) == ORDINARY_ROWS
            for visitor, row in examples.values():
                result = visitor.get(row.url)
                assert result.status_code == 200
                records = result.context["page_obj"]
                assert records.object_list and records.paginator.count == row.count


def test_definitions_gives_the_oldest_date_promised_for_a_nonempty_row(client, agent, clinic):
    """Page help's 'Check what a row counts' task promises a date after each definition."""
    client.force_login(agent)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    row = next(row for row in response.context["queues"] if row.row.key == "no-contact")
    assert row.count == 1
    body = response.content.decode().split('<dl class="vr-dashboard-definitions">', 1)[1]
    facts = ElementTree.fromstring("<dl>" + body.split("</dl>", 1)[0] + "</dl>")
    definition = next(fact.find("dd") for fact in facts if fact.findtext("dt") == row.label)
    help_path = settings.BASE_DIR / "docs/pages/core/dashboard.json"
    help_tasks = json.loads(help_path.read_text())["tasks"]
    steps = [step for task in help_tasks for step in task["steps"]]
    promise = (
        "Each row's definition is followed by the exact date, or date and time, of its oldest."
    )
    assert promise not in steps or definition.find("time") is not None, (
        f"Help promises an oldest date after every definition, but {row.label!r} has none."
    )
