from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from nonconformance import capa_services, services
from nonconformance.models import Effectiveness, Impact, Status
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db


@pytest.fixture
def owned(module_on, agent, lead):
    with happened_at(datetime(2026, 10, 1, 12, tzinfo=UTC)):
        nc = services.raise_nonconformance(
            actor=agent,
            title="Unreadable labels",
            description="Labels from the synthetic order ORD-TEST-000204 did not scan.",
            source="internal",
            severity="minor",
        )
        return services.set_owner(
            reason="Assign someone to investigate.",
            actor=lead,
            nc=nc,
            expected_revision=nc.revision,
            owner=agent,
        )


def test_progress_dates_show_actual_entries_and_keep_the_latest_on_reopening(
    client, owned, lead, agent
):
    with happened_at(datetime(2026, 10, 2, 12, tzinfo=UTC)):
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=owned,
            expected_revision=owned.revision,
            status=Status.INVESTIGATING,
        )
    with happened_at(datetime(2026, 10, 3, 12, tzinfo=UTC)):
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            status=Status.VERIFICATION,
        )
        nc = services.record_impact(
            reason="Document the results review.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            impact=Impact.NONE,
            impact_assessment="Checked the sample order against the instrument output.",
        )
        nc = services.record_effectiveness(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            result=Effectiveness.NO_ACTION_NEEDED,
            note="The test stopped before work began.",
        )
        capa_services.record_no_capa(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            note="The affected printer was a disconnected test unit.",
        )
        nc.refresh_from_db()
    with happened_at(datetime(2026, 10, 4, 12, tzinfo=UTC)):
        nc = services.close(actor=lead, nc=nc, expected_revision=nc.revision, note="Reviewed.")
    client.force_login(lead)
    url = reverse("nonconformance:detail", args=[nc.pk])
    closed = client.get(url)
    assert closed.context["closing_hint"] == ""
    assert closed.context["stages"][-1][2] == nc.closed_at

    with happened_at(datetime(2026, 10, 5, 12, tzinfo=UTC)):
        services.reopen(
            actor=lead, nc=nc, expected_revision=nc.revision, reason="The test was repeated."
        )
    reopened = client.get(url)
    assert [
        (code, entered.date().isoformat() if entered else None)
        for code, label, entered in reopened.context["stages"]
    ] == [
        (Status.OPEN, "2026-10-01"),
        (Status.INVESTIGATING, "2026-10-05"),
        (Status.CORRECTIVE_ACTION, None),
        (Status.VERIFICATION, "2026-10-03"),
        (Status.CLOSED, "2026-10-04"),
    ]
    assert reopened.context["closing_hint"] == "Move it to Verification first."
    assert b"Step 2 of 5" in client.get(reverse("nonconformance:list")).content


def test_readers_see_the_same_first_work_requirement_and_overdue_action(client, owned, lead, tech):
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=lead,
        nc=owned,
        expected_revision=owned.revision,
        status=Status.VERIFICATION,
    )
    url = reverse("nonconformance:detail", args=[nc.pk])
    client.force_login(tech)
    response = client.get(url)
    assert response.context["closing_hint"] == "Record the decision on reported results first."
    assert not response.context["can_work"]
    assert client.get(reverse("nonconformance:close", args=[nc.pk])).status_code == 403
    nc = services.record_impact(
        reason="Document the results review.",
        actor=lead,
        nc=nc,
        expected_revision=nc.revision,
        impact=Impact.NONE,
        impact_assessment="Compared synthetic order labels with the order list.",
    )
    past = timezone.now() - timedelta(days=3)
    with happened_at(past):
        action = services.add_action(
            reason="Address the cause found in the review.",
            actor=lead,
            nc=nc,
            expected_revision=nc.revision,
            description="Replace the print head.",
            assignee=tech,
            due_on=timezone.localdate(),
        )
    expected = "Finish or cancel its open actions first. 1 overdue action."
    assert client.get(url).context["closing_hint"] == expected
    client.force_login(lead)
    assert client.get(url).context["closing_hint"] == expected
    nc.refresh_from_db()
    services.finish_action(
        actor=tech,
        nc=nc,
        expected_revision=nc.revision,
        action=action,
        done=True,
        note="Print head replaced.",
    )
    response = client.get(url)
    assert response.context["closing_hint"] == (
        "Record an effectiveness check that allows closing first."
    )
    assert response.context["done_count"] == 1 and response.context["overdue_count"] == 0
