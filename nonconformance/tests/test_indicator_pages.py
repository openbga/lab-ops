"""Indicator register, shared action dialogs and the monthly review preview."""

from decimal import Decimal

import pytest
from django.urls import reverse

from desk.problem_reasons.models import ProblemReason
from desk.report_forms import month_key
from locations.models import Region
from nonconformance import indicators
from nonconformance.indicator_models import Indicator, Measure
from nonconformance.indicator_periods import shift, this_month
from nonconformance.tests.test_indicator_domain import create
from nonconformance.tests.test_indicator_domain import indicator as indicator
from region_access.models import RegionGrant, RegionPolicy
from taxonomy.models import RequestCategory

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def url(action, record=None, month=None):
    args = [record.pk] if record else []
    if month:
        args.append(month_key(month))
    return reverse(f"nonconformance:indicator-{action}", args=args)


def history(family, record):
    return reverse("record_history:detail", args=[family, record.pk])


@pytest.mark.parametrize(
    "action", ["list", "detail", "create", "edit", "retire", "value", "review"]
)
def test_access_and_module_switch(client, action, lead, admin, portal, tech, indicator, module_on):
    record = None if action in ("list", "create") else indicator
    path = url(action, record, indicator.starts_on if action in ("value", "review") else None)
    assert client.get(path).status_code == 302
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=lead, region=Region.objects.create(name="West"), granted_by=admin
    )
    RegionGrant.objects.create(user=admin, granted_by=admin)
    for user in (lead, portal, tech):
        client.force_login(user)
        response = client.get(path)
        assert response.status_code == 403
        assert indicator.name not in response.text
        if action not in ("list", "detail"):
            assert client.post(path).status_code == 403
    client.force_login(admin)
    response = client.get(path)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    module_on.is_enabled = False
    module_on.save()
    for response in (client.get(path), client.post(path)):
        assert response.status_code == 404
        assert "no-store" in response["Cache-Control"]


def test_create_edit_retire_and_filter(client, lead, tech, admin):
    client.force_login(lead)
    path = url("create")
    assert "No indicators yet" in client.get(url("list")).text
    details = {
        "name": "Office calls",
        "definition": "Calls from the monthly register.",
        "starts_on": month_key(this_month()),
        "review_months": "3",
        "owner": admin.pk,
        "measure": "manual",
        "direction": "minimum",
        "unit": "calls",
        "target": "26.1001",
    }
    for field, value in (("owner", tech.pk), ("starts_on", "2024-1"), ("unit", "")):
        form = client.post(path, {**details, field: value}).context["form"]
        assert field in form.errors
        assert form["target"].value() == "26.1001"
    assert not Indicator.objects.exists()
    saved = client.post(path, details)
    record = Indicator.objects.get()
    assert saved.url == url("detail", record)
    assert record.owner == admin
    assert record.target == Decimal("26.1001")
    other = create(lead)

    def rows(**filters):
        return list(client.get(url("list"), filters).context["page_obj"])

    assert rows(assignment="mine") == [other]
    assert rows(q=record.number.lower()) == [record]
    assert rows(q="CALLS") == [record]
    assert rows(status="invalid") == []
    assert rows(sort="-name") == [other, record]
    edit = {"name": "Calls", "owner": lead.pk, "definition": "Calls.", "expected_revision": 1}
    assert "reason" in client.post(url("edit", record), edit).context["form"].errors
    edit["reason"] = "Office handover."
    assert client.post(url("edit", record), edit).url == saved.url
    assert indicators.STALE in client.post(url("edit", record), edit).text
    assert rows(assignment="mine") == [other, record]
    retire = {"expected_revision": 2, "reason": "Register closed."}
    assert client.post(url("retire", record), retire).url == saved.url
    assert rows() == [other]
    assert rows(status="retired") == [record]
    assert rows(status="any") == [other, record]
    assert client.get(url("edit", record)).url == saved.url
    ended = client.get(saved.url)
    assert ended.context["period"].end == this_month()
    assert url("edit", record) not in ended.text
    assert "Office handover." in ended.text


def monthly_table(page):
    return page.text.split('aria-label="Monthly values"', 1)[1].split("</table>", 1)[0]


def test_review_missing_figures_correct_and_compare(client, lead, admin, indicator):
    client.force_login(lead)
    start = indicator.starts_on
    review_url = url("review", indicator, start)
    value_url = url("value", indicator, shift(start, 1))
    detail = url("detail", indicator)
    period_url = detail + "?period=" + month_key(start)
    missing = "Some monthly values are missing."
    changed = "A monthly value changed after this review."
    for path in (detail, review_url):
        page = client.get(path)
        assert missing in page.text and "5.0001" in page.text
        assert page.context["period"].start == start
        assert len(page.context["rows"]) == 2
    decision = {"expected_revision": 1, "action": "Request the office figures."}
    assert client.post(review_url, decision).url == period_url
    client.force_login(admin)
    data = {"expected_revision": 2, "value": "5.0000", "note": "Reconciled call list."}
    assert "note" in client.post(value_url, {**data, "note": ""}).context["form"].errors
    assert client.post(value_url, data).url == period_url
    for path in (detail, review_url):
        page = client.get(path)
        assert changed in page.text and missing in page.text
        assert "Missed" in monthly_table(page) and data["note"] in monthly_table(page)
    correction = {"expected_revision": 3, "value": "5.0001", "note": "Updated list."}
    assert "reason" in client.post(value_url, correction).context["form"].errors
    correction["reason"] = "Late figures."
    assert client.post(value_url, correction).url == period_url
    stale = client.post(review_url, {**decision, "expected_revision": 3, "reason": "Revisit."})
    assert indicators.STALE in stale.text
    assert stale.context["form"]["action"].value() == decision["action"]
    action = {"expected_revision": 4, "action": "Await the first month."}
    assert "reason" in client.post(review_url, action).context["form"].errors
    assert client.post(review_url, {**action, "reason": "Partial return."}).url == period_url
    result = client.get(period_url)
    assert changed not in result.text and "Met" in monthly_table(result)
    assert action["action"] in result.text
    assert history("indicator", indicator) in result.text
    assert history("indicator_value", indicator.values.get()) in result.text
    assert history("indicator_review", indicator.reviews.get()) in result.text


def test_period_links_and_invalid_dates(client, lead, indicator):
    client.force_login(lead)
    detail = url("detail", indicator)
    initial = client.get(detail)
    current = this_month()
    latest = initial.context["next_url"]
    assert latest == detail + "?period=" + month_key(current)
    page = client.get(latest)
    assert "Provisional" in monthly_table(page)
    assert "Some monthly values are missing." not in page.text
    assert not page.context["next_url"]
    assert page.context["previous_url"] == detail + "?period=" + month_key(indicator.starts_on)
    for invalid in ("", "no-month", "2024-13", month_key(shift(current, 1))):
        assert client.get(detail, {"period": invalid}).status_code == 404
    for month in (current, shift(current, 1), shift(indicator.starts_on, -1)):
        for action in ("review", "value"):
            path = url(action, indicator, month)
            assert client.get(path).status_code == 404
            assert client.post(path).status_code == 404
    middle = shift(indicator.starts_on, 1)
    assert client.get(url("review", indicator, middle)).status_code == 404
    assert client.get(detail, {"period": month_key(middle)}).status_code == 404


def test_zero_count_and_no_activity_are_distinct(client, lead):
    client.force_login(lead)
    count = create(lead, measure=Measure.TICKETS, unit="", target=0)
    rate = create(lead, measure=Measure.RESPONSES, unit="", target=0)
    assert client.get(url("value", count, count.starts_on)).status_code == 404
    page = client.get(url("detail", count))
    assert "No activity" not in monthly_table(page)
    assert all(row.value == 0 and row.met for row in page.context["rows"])
    for path in (url("detail", rate), url("review", rate, rate.starts_on)):
        page = client.get(path)
        assert "No activity" in monthly_table(page) and "No comparison" in monthly_table(page)
        assert "0 / 0" in monthly_table(page)


def test_problem_reason_is_identified_on_both_readings(client, lead, group):
    category = RequestCategory.objects.create(
        key="requisition-information", name="Office requests", parent=group
    )
    reason = ProblemReason.objects.create(
        category=category, name="Missing reference", updated_by=lead
    )
    client.force_login(lead)
    label = f"{category.name} · {reason.name}"
    assert label in client.get(url("create")).text
    record = create(lead, measure=Measure.PROBLEMS, unit="", target=1, problem_reason=reason)
    for path in (url("detail", record), url("review", record, record.starts_on)):
        assert label in client.get(path).text
