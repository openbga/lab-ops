"""Seeded administrators and supervisors record, review and check monthly indicators."""

import re
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import expect

from accounts.models import User
from desk.reporting import DeskReports
from nonconformance.indicator_models import Indicator
from nonconformance.indicator_periods import shift

pytestmark = pytest.mark.django_db(transaction=True)

MANUAL_INDICATOR = "Example service checks"
RESPONSE_INDICATOR = "Example response performance"
NOTE = "Counted from the example desk checklist."
CORRECTED_NOTE = "Counted from the complete example desk checklist."
REASON = "The second checklist was missing from the original count."
ACTION = "Discuss the checklist at the next desk meeting."


def _open_indicator_list(page):
    if page.viewport_size["width"] < 576:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu", exact=True
        ).press("Enter")
        expect(page.get_by_role("dialog", name="Primary")).to_be_focused()
    page.get_by_role("list", name="Quality", exact=True).get_by_role(
        "link", name="Quality indicators", exact=True
    ).press("Enter")
    expect(page).to_have_url(reverse("nonconformance:indicator-list"))


def _open_indicator(page, name):
    row = page.get_by_role("row").filter(has_text=name)
    row.get_by_role("link", name=re.compile(r"^QI-\d+$")).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_contain_text(name)


def _open_form(page, action):
    page.get_by_role("link", name=action, exact=True).press("Enter")
    dialog = page.get_by_role("dialog", name=action, exact=True)
    expect(dialog).to_be_visible()
    return dialog


def _save(dialog, action):
    dialog.get_by_role("button", name=action, exact=True).press("Enter")
    expect(dialog).to_be_hidden()


def _check_layout(page, theme):
    expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#vr-form-dialog.show .modal-body").evaluate_all(
        "bodies => bodies.every(el => el.scrollWidth <= el.clientWidth)"
    )


def _check_calculated_months(page, role):
    indicator = Indicator.objects.get(name=RESPONSE_INDICATOR)
    reports = DeskReports(User.objects.get(username=f"demo_{role}"), now=timezone.now())
    months = page.get_by_role("region", name="Monthly values")
    measured_months = 0
    for offset in range(3):
        month = shift(indicator.starts_on, offset)
        label = month.strftime("%Y-%m")
        row = months.get_by_role("row").filter(has_text=label)
        expect(row).to_be_visible()
        (_, met, missed, _pending), _resolution = reports.export(
            reports.month(month), "targets"
        ).rows
        if total := met + missed:
            measured_months += 1
            rate = Decimal(met) * 100 / total
            expect(row).to_contain_text(f"{rate:.2f}%")
            expect(row).to_contain_text(f"{met} / {total}")
        else:
            expect(row).to_contain_text("No activity")
    assert measured_months > 0, "The example desk should have completed first response clocks."


@pytest.mark.parametrize(
    ("role", "theme", "width"),
    [
        pytest.param("admin", "light", 1280, id="desktop-admin"),
        pytest.param("supervisor", "dark", 360, id="phone-supervisor"),
    ],
)
def test_monthly_values_review_and_correction(page, sign_in_as, role, theme, width):
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(color_scheme=theme)
    sign_in_as(role)
    main = page.get_by_role("main")
    _open_indicator_list(page)
    _check_layout(page, theme)
    _open_indicator(page, MANUAL_INDICATOR)
    expect(main.get_by_text("Some monthly values are missing.", exact=False)).to_be_visible()

    record = "Record value"
    dialog = _open_form(page, record)
    field(dialog, "Value").fill("3.1256")
    field(dialog, "Note").fill(NOTE)
    _check_layout(page, theme)
    _save(dialog, record)
    monthly_values = main.get_by_role("region", name="Monthly values")
    expect(monthly_values).to_contain_text("3.1256")
    expect(monthly_values.get_by_text(NOTE, exact=True)).to_be_visible()
    expect(monthly_values.get_by_text("Missed", exact=True)).to_be_visible()

    review = "Record review"
    dialog = _open_form(page, review)
    field(dialog, "Action decided").fill(ACTION)
    _check_layout(page, theme)
    _save(dialog, review)
    expect(
        main.get_by_role("region", name="Review").get_by_text(ACTION, exact=True)
    ).to_be_visible()

    correct = "Correct value"
    dialog = _open_form(page, correct)
    value = field(dialog, "Value")
    expect(value).to_have_value("3.1256")
    value.fill("5.1256")
    field(dialog, "Note").fill(CORRECTED_NOTE)
    dialog.get_by_role("button", name=correct, exact=True).press("Enter")
    reason = field(dialog, "Reason")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(value).to_have_value("5.1256")
    expect(field(dialog, "Note")).to_have_value(CORRECTED_NOTE)
    reason.fill(REASON)
    _save(dialog, correct)
    expect(monthly_values).to_contain_text("5.1256")
    expect(monthly_values.get_by_text(CORRECTED_NOTE, exact=True)).to_be_visible()
    expect(monthly_values.get_by_text("Met", exact=True)).to_be_visible()
    expect(
        main.get_by_text("A monthly value changed after this review.", exact=False)
    ).to_be_visible()
    expect(
        main.get_by_role("region", name="Review").get_by_text(ACTION, exact=True)
    ).to_be_visible()
    _check_layout(page, theme)

    monthly_values.get_by_role("link", name="Record history", exact=True).press("Enter")
    expect(
        main.get_by_role("region", name="History").get_by_text(REASON, exact=False)
    ).to_be_visible()

    _open_indicator_list(page)
    _open_indicator(page, RESPONSE_INDICATOR)
    _check_calculated_months(page, role)
    _check_layout(page, theme)
    assert page.console_errors == []
