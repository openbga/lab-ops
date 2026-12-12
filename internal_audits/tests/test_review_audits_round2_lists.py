"""The finding list's code order, full statement, and laboratory response dates."""

from datetime import UTC, date, datetime, timedelta
from html import escape

import pytest
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.test.html import parse_html
from django.utils import timezone

from internal_audits import services
from internal_audits.models import Finding
from internal_audits.tests.conftest import go
from internal_audits.tests.test_pages import main, record, url
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db


@pytest.fixture
def start_audit(make_audit, sup):
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Correction", other_classes="Observation"
    )

    def start(**values):
        audit = make_audit(**values)
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        return go(services.start, sup, audit, reason="The audit team is ready to begin.")

    return start


@pytest.mark.parametrize("descending", [False, True], ids=["ascending", "descending"])
def test_finding_code_sort_is_numeric_across_pages(client, start_audit, sup, descending):
    first_audit = start_audit()
    second_audit = start_audit()
    # Use sparse existing finding numbers without materializing billions of historical rows.
    # Interleave insertion by audit and reverse the number sequence, so PK order cannot pass.
    numbers = [*range(1, 13), 100_003, 2_147_483_647]
    records = [
        Finding(
            audit=audit,
            number=number,
            statement="Temperature inspection.",
            requirement="Synthetic procedure R4.",
            evidence="Synthetic worksheet 17.",
            finding_class="Observation",
            needs_action=False,
            recorded_by=sup,
        )
        for number in reversed(numbers)
        for audit in (second_audit, first_audit)
    ]
    Finding.objects.bulk_create(records)
    client.force_login(sup)
    sort = "-code" if descending else "code"
    expected = sorted(((row.audit_id, row.number) for row in records), reverse=descending)
    seen = []
    for page_number, page_size in [(1, 25), (2, 3)]:
        response = client.get(
            url("finding-list"), {"sort": sort, "per_page": 25, "page": page_number}
        )
        assert response.status_code == 200
        result = response.context["page_obj"]
        assert result.number == page_number and len(result) == page_size
        seen.extend((row.audit_id, row.number) for row in result)
    assert seen == expected


@pytest.mark.parametrize("length", [159, 160, 161, 1000])
def test_finding_statement_is_read_in_full_once_at_the_truncation_boundary(
    client, start_audit, sup, length
):
    prefix = 'Quality & calibration of “R4” and "R5": '
    statement = prefix + "é" * (length - len(prefix))
    record(start_audit(), sup, statement=statement)
    client.force_login(sup)
    html = main(client.get(url("finding-list")))
    tbody = html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    cell = parse_html(tbody.split("<td", 1)[1].split(">", 1)[1].split("</td>", 1)[0])
    full = escape(statement)
    if length <= 160:
        assert cell.count(parse_html(f'<span class="vr-break-anywhere">{full}</span>')) == 1
        assert 'aria-hidden="true"' not in str(cell)
    else:
        preview = escape(statement[:159] + "…")
        assert (
            cell.count(
                parse_html(
                    '<span class="vr-break-anywhere" aria-hidden="true" '
                    f'title="{full}">{preview}</span>'
                )
            )
            == 1
        )
        assert cell.count(parse_html(f'<span class="visually-hidden">{full}</span>')) == 1


@override_settings(TIME_ZONE="Pacific/Auckland")
def test_overdue_changes_at_laboratory_midnight_while_caller_is_still_on_yesterday(
    client, start_audit, sup
):
    due = date(2026, 5, 1)
    midnight = datetime(2026, 5, 1, 12, tzinfo=UTC)
    with timezone.override("America/Los_Angeles"):
        with happened_at(midnight - timedelta(minutes=1)):
            audit = start_audit()
            finding = record(audit, sup, respond_by=due)
            client.force_login(sup)
            before = client.get(url("finding-list"), {"show": "overdue"})
            assert list(before.context["page_obj"]) == []

        with happened_at(midnight):
            overdue = client.get(url("finding-list"), {"show": "overdue"})
            assert list(overdue.context["page_obj"]) == [finding]
            rows = client.get(url("list")).context["page_obj"]
            assert rows[0].overdue_finding_count == 1
            assert client.get(url("detail", audit.pk)).context["findings"][0].overdue

            with pytest.raises(ValidationError) as refused:
                record(audit, sup, respond_by=due)
            assert "respond_by" in refused.value.message_dict
            # A correction can retain an existing response date that has since become overdue.
            updated = go(
                services.update_finding,
                sup,
                audit,
                finding=finding,
                statement="Spelling corrected.",
                finding_class="Observation",
                class_rule=False,  # Adopted: the rule as the form offered it, apart from the name
                requirement=finding.requirement,
                evidence=finding.evidence,
                respond_by=due,
                reason="Clarify the evidence collected.",
            )
            assert updated.respond_by == due


@override_settings(TIME_ZONE="America/New_York")
def test_fall_clock_change_keeps_the_same_laboratory_due_day(client, start_audit, sup):
    due = date(2026, 11, 1)
    earlier = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    later = earlier + timedelta(hours=1)
    with timezone.override("Pacific/Honolulu"):
        with happened_at(earlier):
            audit = start_audit()
            finding = record(audit, sup, respond_by=due)
            client.force_login(sup)
        # The New York clocks display 01:30 twice, while Honolulu still shows October 31.
        for instant in (earlier, later):
            with happened_at(instant):
                assert services.laboratory_today() == due
                assert not list(
                    client.get(url("finding-list"), {"show": "overdue"}).context["page_obj"]
                )
                assert not client.get(url("detail", audit.pk)).context["findings"][0].overdue
                with pytest.raises(ValidationError) as refused:
                    record(audit, sup, respond_by=due - timedelta(days=1))
                assert "respond_by" in refused.value.message_dict
        assert list(Finding.objects.filter(audit=audit)) == [finding]
