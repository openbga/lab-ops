"""Laboratory filters, detail and summary counts keep the shared quality system in view."""

import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import filter_button

from core.modules import set_enabled
from desk.services import create_request
from internal_audits import programme_services
from internal_audits import services as audit_services
from locations.models import PerformingLaboratory
from nonconformance import capa_services
from nonconformance import services as nc_services
from nonconformance.models import CapaActionKind, CapaOrigin, Nonconformance, Severity, Source
from region_access.models import RegionPolicy
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db(transaction=True)

LABORATORY = "Performing laboratory"
WHOLE = "Whole organization"
TITLE_PREFIX = "Quality scope sample"


@pytest.fixture
def staff():
    password = secrets.token_urlsafe(24)
    admin = make_user("quality_setup", password, "admin")
    supervisor = make_user("quality_supervisor", password, "supervisor")
    reader = make_user("quality_reader", password, "technical")
    for key in ("nonconformance", "internal_audits"):
        set_enabled(
            actor=admin, key=key, enabled=True, expected_revision=0, reason="Synthetic setup."
        )
    return supervisor, reader, password


@pytest.fixture
def laboratories():
    return (
        PerformingLaboratory.objects.create(name="Cedar Laboratory", code="CED"),
        PerformingLaboratory.objects.create(name="Willow Laboratory", code="WIL"),
    )


@pytest.fixture
def capture(page, request, view):
    def save(name):
        widths = (360, 430) if view.phone else (1280,)
        for width in widths:
            page.set_viewport_size({**view.viewport, "width": width})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
                f"{name} overflows at {width}px"
            )
        page.set_viewport_size(view.viewport)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        if directory := request.config.getoption("--screenshots-dir"):
            size = "phone" if view.phone else "desktop"
            page.screenshot(
                path=str(Path(directory) / f"{name}-{size}-{view.theme}.png"),
                animations="disabled",
            )

    return save


def filter_scope(page, view):
    if not view.phone:
        return page
    opener = filter_button(page)
    opener.press("Enter")
    sheet = page.get_by_role("dialog", name="Filter and sort")
    expect(sheet).to_be_visible()
    expect(sheet).to_be_focused()
    return sheet


def select_laboratory(scope, label, value):
    select = native_select(field(scope, LABORATORY))
    control = scope.get_by_role("combobox", name=LABORATORY, exact=True)
    control.press("Enter")
    menu = scope.get_by_role("option", name=label, exact=True)
    expect(menu).to_be_visible()
    control.page.keyboard.type(label)
    control.page.keyboard.press("Enter")
    expect(select).to_have_value(value)


def sample_list(page, route):
    assert page.goto(f"{reverse(route)}?{urlencode({'q': TITLE_PREFIX})}").status == 200
    return page.locator("table[data-vr-grid] tbody tr")


def sort_laboratories(page, view):
    scope = filter_scope(page, view)
    if view.phone:
        page.keyboard.press("Escape")
        expect(scope).to_be_hidden()
        expect(filter_button(page)).to_be_focused()
        scope = filter_scope(page, view)
        sort = scope.locator(".vr-sort-chips").get_by_role("link", name=LABORATORY, exact=True)
    else:
        sort = page.get_by_role("columnheader", name=LABORATORY, exact=True).get_by_role("link")
    sort.press("Enter")
    expect(page).to_have_url(re.compile(r"[?&]sort=laboratory(?:&|$)"))


def choose_filter(page, view, label, value, capture, name):
    scope = filter_scope(page, view)
    more = scope.get_by_role("button", name="More filters")
    if more.is_visible() and more.get_attribute("aria-expanded") == "false":
        more.press("Enter")
    capture(f"{name}-filters")
    before = page.url
    select_laboratory(scope, label, value)
    assert page.url == before
    scope.get_by_role("button", name="Apply", exact=True).press("Enter")
    expect(page).to_have_url(re.compile(rf"[?&]laboratory={value}(?:&|$)"))


def record_link(page, record):
    return page.locator("table[data-vr-grid] tbody").get_by_role(
        "link", name=record.number, exact=True
    )


def expect_detail_laboratory(page, expected):
    label = page.locator("dt").filter(has_text=re.compile(rf"^{LABORATORY}$")).first
    expect(label.locator("xpath=following-sibling::dd[1]")).to_have_text(expected)
    label.scroll_into_view_if_needed()


def laboratory_summary_row(page, laboratory):
    return page.locator('table[aria-labelledby="laboratories-heading"] tbody tr').filter(
        has=page.get_by_role("rowheader", name=laboratory, exact=True)
    )


def raise_cedar_nonconformance(page, cedar, capture):
    assert page.goto(reverse("nonconformance:list")).status == 200
    page.get_by_role("link", name="New nonconformance", exact=True).first.press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    title = f"{TITLE_PREFIX}: {cedar.name}"
    field(dialog, "Title").fill(title)
    field(dialog, "What happened").fill("Synthetic intake review.")
    pick(field(dialog, "Source"), label="Found internally")
    pick(field(dialog, "Severity"), label="Minor")
    select_laboratory(dialog, cedar.name, str(cedar.pk))
    capture("nonconformance-create")
    dialog.get_by_role("button", name="Raise nonconformance", exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect_detail_laboratory(page, cedar.name)
    return Nonconformance.objects.get(title=title, laboratory=cedar)


def test_nonconformance_and_capa_laboratories_keep_ticket_scope(
    page, staff, laboratories, capture, view
):
    cedar, willow = laboratories
    supervisor, reader, password = staff
    sign_in(page, reader.username, password)
    records = [raise_cedar_nonconformance(page, cedar, capture)]
    for laboratory, name in ((willow, willow.name), (None, WHOLE)):
        records.append(
            nc_services.raise_nonconformance(
                actor=supervisor,
                title=f"{TITLE_PREFIX}: {name}",
                description="Synthetic intake review.",
                source=Source.INTERNAL,
                severity=Severity.MINOR,
                laboratory=laboratory,
            )
        )
    capas = [
        capa_services.raise_capa(
            actor=supervisor,
            title=f"{TITLE_PREFIX}: {name}",
            problem="Synthetic intake follow-up.",
            origin=CapaOrigin.PREVENTIVE,
            laboratory=laboratory,
        )
        for laboratory, name in ((cedar, cedar.name), (willow, willow.name), (None, WHOLE))
    ]
    due = timezone.localdate() + timedelta(days=7)

    for nc, capa in zip(records, capas, strict=True):
        nc_services.add_action(
            actor=supervisor,
            nc=nc,
            expected_revision=nc.revision,
            description=TITLE_PREFIX,
            assignee=reader,
            due_on=due,
            reason="Synthetic action assignment.",
        )
        capa_services.add_action(
            actor=supervisor,
            capa=capa,
            expected_revision=capa.revision,
            kind=CapaActionKind.PREVENTIVE,
            description=TITLE_PREFIX,
            owner=reader,
            due_on=due,
            done_when="The intake review is complete.",
            reason="Synthetic action assignment.",
        )
    team = Team.objects.create(name="Cedar intake", slug="cedar-intake", laboratory=cedar)
    group = RequestCategory.objects.create(name="Synthetic services", key="scope-group")
    category = RequestCategory.objects.create(
        name="Synthetic intake review", key="scope-sample", default_team=team, parent=group
    )
    ticket = create_request(
        actor=supervisor,
        category=category,
        subject="Synthetic Cedar ticket outside the reader's scope",
        first_entry_kind="note",
        first_entry_body="Synthetic ticket linked to a shared quality record.",
        channel="internal",
    )
    records[0].refresh_from_db()
    nc_services.link_ticket(
        actor=supervisor,
        nc=records[0],
        expected_revision=records[0].revision,
        request=ticket,
        reason="Synthetic evidence link.",
    )
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    PerformingLaboratory.objects.filter(pk=willow.pk).update(is_active=False)

    rows = sample_list(page, "nonconformance:list")
    expect(rows).to_have_count(3)
    capture("nonconformance-list")
    sort_laboratories(page, view)
    row_names = rows.locator("th[scope=row] a").all_text_contents()
    assert row_names.index(records[0].number) < row_names.index(records[1].number)
    choose_filter(page, view, cedar.name, str(cedar.pk), capture, "nonconformance-list")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text(cedar.name)
    record_link(page, records[0]).press("Enter")
    expect_detail_laboratory(page, cedar.name)
    expect(page.get_by_role("link", name=ticket.number, exact=True)).to_have_count(0)
    expect(page.get_by_text(ticket.subject, exact=True)).to_have_count(0)
    capture("nonconformance-detail")

    rows = sample_list(page, "nonconformance:capa-list")
    expect(rows).to_have_count(3)
    capture("capa-list")
    choose_filter(page, view, f"{willow.name} (inactive)", str(willow.pk), capture, "capa-list")
    expect(rows).to_have_count(1)
    record_link(page, capas[1]).press("Enter")
    expect_detail_laboratory(page, willow.name)
    capture("capa-detail")

    for route, name in (
        ("nonconformance:action-list", "corrective-action-list"),
        ("nonconformance:capa-action-list", "capa-action-list"),
    ):
        assert (
            page.goto(f"{reverse(route)}?{urlencode({'q': TITLE_PREFIX, 'show': 'any'})}").status
            == 200
        )
        expect(page.locator("table[data-vr-grid] tbody tr")).to_have_count(3)
        capture(name)
        choose_filter(page, view, WHOLE, "organization", capture, name)
        rows = page.locator("table[data-vr-grid] tbody tr")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text(WHOLE)

    assert page.goto(reverse("nonconformance:summary")).status == 200
    for lab in laboratories:
        expect(laboratory_summary_row(page, lab.name).get_by_role("cell")).to_have_text(
            ["1", "1", "0"]
        )
    whole = laboratory_summary_row(page, WHOLE)
    expect(whole.get_by_role("cell")).to_have_text(["1", "1", "0"])
    capture("quality-summary")
    assert page.console_errors == []


def test_audit_and_programme_laboratories_are_visible_to_staff(
    page, staff, laboratories, capture, view
):
    cedar, willow = laboratories
    supervisor, reader, password = staff
    team = Team.objects.create(name="Cedar intake", slug="cedar-intake", laboratory=cedar)
    today = timezone.localdate()
    audit_services.save_settings(
        actor=supervisor,
        expected_revision=0,
        action_classes="",
        other_classes="Observation",
        reason="Synthetic finding classes.",
    )
    audits, programmes, items = [], [], []
    for laboratory in (*laboratories, None):
        name = laboratory.name if laboratory else WHOLE
        programme = programme_services.create_programme(
            actor=supervisor,
            title=f"{TITLE_PREFIX}: {name}",
            period_from=today - timedelta(days=30),
            period_to=today + timedelta(days=30),
            approach="Synthetic programme for the intake desk.",
        )
        item = programme_services.add_item(
            actor=supervisor,
            programme=programme,
            expected_revision=programme.revision,
            area="Intake desk",
            processes="Synthetic: reception and labelling.",
            requirements="SYN-1",
            audits_due=1,
            factors=["changes"],
            reason="Synthetic procedure change.",
            laboratory=laboratory,
        )
        programme.refresh_from_db()
        programme_services.approve(
            actor=supervisor,
            programme=programme,
            expected_revision=programme.revision,
            reason="Synthetic coverage review.",
        )
        audit = audit_services.create_audit(
            actor=supervisor,
            title=f"{TITLE_PREFIX}: {name}",
            areas="Intake desk",
            processes="",
            requirements="",
            criteria="Synthetic intake procedure.",
            planned_from=today,
            planned_to=today,
            team=team,
            manager=reader,
            lead=supervisor,
            items=[item],
            laboratory=laboratory,
        )
        audit = audit_services.state_independence(
            actor=supervisor,
            audit=audit,
            expected_revision=audit.revision,
            reason="Synthetic independence statement.",
        )
        audit = audit_services.start(
            actor=supervisor,
            audit=audit,
            expected_revision=audit.revision,
            reason="Synthetic audit opened.",
        )
        audit_services.record_finding(
            actor=supervisor,
            audit=audit,
            expected_revision=audit.revision,
            statement="Synthetic observation for the intake desk.",
            finding_class="Observation",
            requirement="SYN-1",
            evidence="Synthetic intake record reviewed.",
            reason="Synthetic evidence recorded.",
        )
        audits.append(audit)
        programmes.append(programme)
        items.append(item)

    sign_in(page, reader.username, password)
    rows = sample_list(page, "internal_audits:list")
    expect(rows).to_have_count(3)
    capture("audit-list")
    sort_laboratories(page, view)
    choose_filter(page, view, WHOLE, "organization", capture, "audit-list")
    expect(rows).to_have_count(1)
    record_link(page, audits[2]).press("Enter")
    expect_detail_laboratory(page, WHOLE)
    capture("audit-detail")

    rows = sample_list(page, "internal_audits:finding-list")
    expect(rows).to_have_count(3)
    capture("audit-finding-list")
    choose_filter(page, view, cedar.name, str(cedar.pk), capture, "audit-finding-list")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text(cedar.name)

    rows = sample_list(page, "internal_audits:programme-list")
    expect(rows).to_have_count(3)
    capture("programme-list")
    choose_filter(page, view, willow.name, str(willow.pk), capture, "programme-list")
    expect(rows).to_have_count(1)
    record_link(page, programmes[1]).press("Enter")
    item = page.locator(f"#item-{items[1].number}")
    expect(item.get_by_text(willow.name, exact=True)).to_be_visible()
    item.scroll_into_view_if_needed()
    capture("programme-detail")

    assert page.goto(reverse("internal_audits:summary")).status == 200
    for laboratory in (cedar, willow):
        expect(laboratory_summary_row(page, laboratory.name).get_by_role("cell")).to_have_text(
            ["1", "1", "0", "0", "0"]
        )
    whole = laboratory_summary_row(page, WHOLE)
    expect(whole.get_by_role("cell")).to_have_text(["1", "1", "0", "0", "0"])
    page.locator("#laboratories-heading").scroll_into_view_if_needed()
    capture("audit-summary")
    assert page.console_errors == []
