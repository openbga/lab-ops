"""Check findings, their oldest date and the linked list at the laboratory’s midnight."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from internal_audits import services
from internal_audits.models import Finding
from internal_audits.tests.conftest import go
from internal_audits.tests.test_findings_mine_overdue import start_audit as start_audit
from internal_audits.tests.test_pages import record


@pytest.mark.django_db
def test_overdue_finding_owners_dates_and_states_at_laboratory_midnight(
    client, start_audit, sup, aud, manager, tech, settings, monkeypatch
):
    settings.TIME_ZONE = "America/New_York"
    day = date(2026, 12, 10)
    moment = datetime(2026, 12, 11, 4, 59, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: moment)
    yesterday = day - timedelta(days=1)
    audit = start_audit(auditors=[aud])
    earlier = record(audit, sup, statement="Earlier observation", respond_by=day)
    Finding.objects.filter(pk=earlier.pk).update(respond_by=yesterday)
    on_due_date = record(audit, sup, statement="Due observation", respond_by=day)
    later = record(audit, sup, statement="Later observation", respond_by=day + timedelta(days=1))
    record(audit, sup, statement="No date")
    withdrawn = record(audit, sup, statement="Duplicate", respond_by=day)
    go(services.withdraw_finding, sup, audit, finding=withdrawn, reason="Duplicate.")
    closed = record(audit, sup, statement="Completed", respond_by=day)
    Finding.objects.filter(pk=closed.pk).update(
        closed_at=moment, closed_by=sup, closure_note="Checked."
    )

    with timezone.override("Asia/Tokyo"):
        for minutes, expected in [(0, [earlier]), (2, [earlier, on_due_date])]:
            moment += timedelta(minutes=minutes)
            for person in (aud, manager, tech):
                client.force_login(person)
                board = client.get(reverse("dashboard"))
                row = next(item for item in board.context["queues"] if item.row.key == "due")
                wanted = expected if person != tech else []
                active = [earlier, on_due_date, later] if person != tech else []
                assert (row.count, row.oldest_at) == (len(active), yesterday if active else None)
                [part] = row.parts
                assert part["count"] == len(wanted)
                for url, findings in ((row.url, active), (part["url"], wanted)):
                    listed = client.get(url).context["items"]
                    assert [(item["kind"], item["identity"]) for item in listed] == [
                        ("finding-response", str(finding.pk)) for finding in findings
                    ]
                native = client.get(
                    reverse("internal_audits:finding-list"), {"show": "mine-overdue"}
                )
                assert list(native.context["page_obj"]) == wanted

    client.force_login(aud)
    list_url = reverse("internal_audits:finding-list")
    filtered = client.get(
        list_url, {"show": "any", "q": "OBSERVATION", "sort": "-respond_by", "per_page": "50"}
    )
    assert filtered.context["page_obj"].paginator.per_page == 50
    # "Observation" also names the class of every finding, including closed and withdrawn.
    assert filtered.context["page_obj"].paginator.count == 6
    assert list(client.get(list_url, {"show": "any", "q": "duplicate"}).context["page_obj"]) == [
        withdrawn
    ]
    bad_filter = client.get(list_url, {"show": "not-a-view"})
    assert bad_filter.context["filter_form"].has_error("show")
    assert bad_filter.context["page_obj"].paginator.count == 0
