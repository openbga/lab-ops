"""Programme coverage at calendar boundaries and with overlapping audits."""

from datetime import UTC, date, datetime

import pytest

from internal_audits import coverage, services
from internal_audits.tests.test_pages import main, url
from internal_audits.tests.test_programme_coverage import begin, planned_from
from internal_audits.tests.test_programme_services import add, approve, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_programme_round1_coverage import detail


@pytest.mark.parametrize(
    "first,last",
    [
        (date.min, date(1, 12, 31)),
        (date(9999, 1, 1), date.max),
        (date(9999, 12, 28), date.max),
        (date.max, date.max),
        (date(2000, 2, 28), date(2000, 3, 1)),
    ],
)
def test_all_frequencies_partition_the_inclusive_period(first, last):
    days = (last - first).days + 1
    for frequency in range(1, 13):
        ranges = coverage.windows(first, last, frequency)
        assert (ranges[0][0], ranges[-1][1]) == (first, last)
        assert len(ranges) == min(frequency, days)
        assert all(start <= end for start, end in ranges)
        assert all(
            (later[0] - prior[1]).days == 1
            for prior, later in zip(ranges, ranges[1:], strict=False)
        )


@pytest.mark.django_db
def test_summary_counts_each_audits_findings_across_live_rows(
    modules_on, aud, sup, tech, make_audit
):
    programme = write(sup)
    first = add(programme, sup)
    second = add(programme, sup, area="Dispatch")
    approve(programme, sup)
    day = date(2027, 2, 1)
    shared = planned_from(make_audit, [first, second], day, auditors=[aud])
    separate = planned_from(make_audit, second, day, auditors=[aud])
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Correction", other_classes="Observation"
    )
    for audit, count in [(shared, 2), (separate, 1)]:
        begin(
            audit,
            datetime(2027, 2, 1, 18, tzinfo=UTC),
            [aud],
            sup,
            findings=[{"respond_by": day}] * count,
        )
    reader = browser(tech)
    response = detail(reader, programme)
    assert [row.open_findings for row in response.context["live_rows"]] == [2, 3]
    assert response.context["open_findings"] == 3
    remove(programme, sup, second)
    response = detail(reader, programme)
    assert response.context["removed_rows"][0].open_findings == 3
    assert response.context["open_findings"] == 2


@pytest.mark.django_db
def test_invalid_filter_message_agrees_with_the_rows_shown(modules_on, sup, tech):
    programme = write(sup)
    reader = browser(tech)
    address = url("programme-list")
    assert programme in reader.get(address, {"show": "any"}).context["page_obj"]
    response = reader.get(address, {"show": "any", "status": "unrecognized"})
    assert response.context["filter_form"].errors
    assert list(response.context["page_obj"]) == []
    assert "No programmes are hidden by an invalid filter." not in main(response), (
        "All rows were hidden while the message says no programmes are hidden."
    )
