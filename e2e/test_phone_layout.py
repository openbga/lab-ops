"""Phone use (docs/ui-standards.md section 13) on every frame page: at the narrowest and widest
phone widths there is no horizontal page scrolling and no control under 44px, except links
inside running text (WCAG 2.5.8). Add a page here when you add one to the frame."""

import re

import pytest
from conftest import Lab, View
from django.urls import reverse
from helpers import contrast_ratio, grid_search, sign_in
from mail_dialogs import seed_mail_pages
from playwright.sync_api import Page, expect

from locations.models import INITIAL_LABORATORY_ID

pytestmark = pytest.mark.django_db(transaction=True)

PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]
ANONYMOUS = ["/accounts/login/", "/accounts/password/reset/"]
STAFF = [
    "/continuity/",
    "/continuity/exercises/",
    "/agreements/",
    "/lab/ticket-email/",
    "/privacy/settings/",
    "/",
    "/clients/",
    "/clients/?active=yes&contacts=none",
    "/clients/{clinic}/",
    "/clients/new/",
    "/clients/{clinic}/edit/",
    "/clients/{clinic}/contacts/new/",
    "/setup/rules/",
    "/setup/reply-templates/",
    "/setup/ticket-tags/",
    "/client-notices/",
    "/setup/problem-reasons/",
    "/setup/rule-tables/",
    "/setup/locations/",
    "/time/settings/",
    "/setup/region-access/",
    "/teams/access/",
    "/quality/service-risks/",
    "/quality/proficiency/",
    "/quality/indicators/",
    "/audits/assessments/",
    "/equipment/",
    "/inventory/",
    "/checklists/",
    "/management-reviews/",
    "/management-reviews/actions/",
    "/documents/changes/",
    "/validation/",
    "/validation/reviews/",
    "/training/",
    "/training/people/",
    "/training/competency/",
    "/training/declarations/",
    "/training/{training}/",
    "/training/people/{attendee}/",
    "/lab/security/",
    "/lab/security/reasons/",
    "/lab/announcements/",
    "/lab/announcements/new/",
    "/lab/record-retention/",
    "/lab/scheduled-jobs/",
    "/lab/scheduled-jobs/settings/",
    "/whats-new/",
    "/accounts/password/change/",
    "/accounts/email/",
    "/accounts/2fa/",
]

# Controls a finger must hit. A link is exempt only when it sits in running text.
PROBE = """() => {
  const found = [];
  const inText = el => el.tagName === 'A' && getComputedStyle(el).display === 'inline'
    && !!el.closest('p, td, dd, .vr-facts, .form-text, .vr-form-note, label, .alert, '
      + '.breadcrumb, .vr-change-summary');
  const controls = 'a[href], button, '
    + 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), '
    + 'select:not(.tomselected), textarea, summary, .ts-wrapper, .form-check-label';
  for (const el of document.querySelectorAll(controls)) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility === 'hidden') continue;
    if (el.closest('[hidden], .visually-hidden, .visually-hidden-focusable, .d-none')) continue;
    if (el.matches('input.tomselected, .ts-control input') || inText(el)) continue;
    if (r.height < 43.5) {
      const name = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
      const tag = `${el.tagName.toLowerCase()}.${el.className}`;
      found.push(`${tag} "${name.slice(0, 40)}" ${Math.round(r.height)}px`);
    }
  }
  return {overflow: document.documentElement.scrollWidth - window.innerWidth, small: found};
}"""


def check(page: Page, where: str, problems: list):
    result = page.evaluate(PROBE)
    if result["overflow"] > 0:
        problems.append(f"{where}: page scrolls sideways by {result['overflow']}px")
    problems.extend(f"{where}: {item}" for item in result["small"])


def test_phone_quick_actions_stay_reachable_with_large_text(page: Page, sign_in_as):
    page.set_viewport_size(PHONES[0])
    sign_in_as("admin")
    page.goto("/requests/?view=all")
    bar = page.get_by_role("navigation", name="Quick actions")
    action = page.locator(".vr-page-actions").get_by_role("link", name="New ticket")
    expect(action).to_have_css("position", "fixed")

    action.focus()
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    expect(action).not_to_have_css("position", "fixed")
    expect(action).to_be_focused()
    expect(action).to_be_in_viewport(ratio=1)
    action.press("Enter")
    expect(page.get_by_role("dialog", name="New ticket")).to_be_visible()
    page.keyboard.press("Escape")
    expect(action).to_be_focused()
    page.evaluate("document.documentElement.style.fontSize = ''")
    expect(action).to_have_css("position", "fixed")
    expect(action).to_be_focused()

    page.evaluate("document.documentElement.style.fontSize = '200%'")
    bar.get_by_role("button", name="Menu").click()
    expect(page.locator("#vr-nav")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#vr-nav")).to_be_hidden()
    bar.get_by_role("link", name="Find").click()
    page.wait_for_url("**/requests/find/")


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_frame_pages_fit_a_phone_with_44px_targets(page: Page, demo: Lab, phone):
    from accounts.models import User
    from agreements.models import Agreement, Supplier
    from checklists.models import ChecklistRun
    from checklists.onboarding.models import OnboardingRun
    from clients.models import Client
    from continuity.models import Disruption, Exercise
    from documents.changes.models import ChangeRecord, ChangeState
    from equipment.models import Asset
    from inventory.models import Lot
    from request_forms.stock_models import SupplyStockCount
    from teams.models import Team
    from training.declarations.models import DeclarationResponse
    from training.models import TrainingRevision, TrainingType
    from training.personnel.models import Credential

    clinic = Client.objects.get(account_number="EXCLIN").pk
    training = TrainingRevision.objects.get(kind=TrainingType.GENERAL).record_id
    attendee = User.objects.get(username="demo_client_services").pk
    page.set_viewport_size(phone)
    problems = []
    for url in ANONYMOUS:
        page.goto(url)
        check(page, url, problems)

    sign_in(page, "demo_admin", demo.password)
    for url in STAFF:
        page.goto(url.format(clinic=clinic, training=training, attendee=attendee))
        check(page, url, problems)

    credential = Credential.objects.get()
    agreement = Agreement.objects.get(client__isnull=False)
    stock = SupplyStockCount.objects.get()
    gloves = Lot.objects.get(number="GL-042")
    logistics = Team.objects.get(slug="logistics")
    for route, args in (
        ("checklists:templates", []),
        ("continuity:detail", [Disruption.objects.get().pk]),
        ("continuity:exercise", [Exercise.objects.get().pk]),
        ("agreements:supplier", [Supplier.objects.get().pk]),
        ("agreements:client-list", [clinic]),
        ("agreements:detail", [agreement.pk]),
        ("checklists:template", [ChecklistRun.objects.get().template_id]),
        ("inventory:item", [gloves.item_id]),
        ("inventory:lot", [gloves.pk]),
        ("equipment:detail", [Asset.objects.get(tag="DISP-01").pk]),
        ("checklists:detail", [ChecklistRun.objects.get().pk]),
        ("checklists:onboarding-list", [OnboardingRun.objects.get().client_id]),
        ("checklists:onboarding-detail", [OnboardingRun.objects.get().pk]),
        ("documents:changes:detail", [ChangeRecord.objects.get(state=ChangeState.DRAFT).pk]),
        ("training:declarations:detail", [DeclarationResponse.objects.get().assignment_id]),
        ("training:person", [credential.person_id]),
        ("training:personnel:detail", [credential.person_id, credential.pk]),
        ("teams:supply-stock-item", [logistics.pk, stock.item_id]),
    ):
        url = reverse(route, args=args)
        assert page.goto(url).status == 200
        check(page, url, problems)

    for route, args in (
        ("lab-profile", []),
        ("lab-profile-edit", []),
        ("lab-logo-edit", []),
        ("lab-certificate-create", []),
        ("lab-contact-edit", ["privacy"]),
    ):
        url = reverse(route, args=[INITIAL_LABORATORY_ID, *args])
        assert page.goto(url).status == 200
        check(page, url, problems)

    # Surfaces that open over a page: the navigation drawer, page help and a form dialog.
    page.goto("/clients/")
    page.get_by_role("navigation", name="Quick actions").get_by_role("button", name="Menu").click()
    page.locator("#vr-nav.show").wait_for()
    check(page, "navigation drawer", problems)
    page.keyboard.press("Escape")
    page.locator("#vr-nav.show").wait_for(state="detached")
    page.locator("[data-vr-documentation-toggle]").first.click()
    page.locator("#vr-documentation").wait_for()
    check(page, "page help", problems)
    page.get_by_role("button", name="Close documentation").click()
    page.goto(f"/clients/{clinic}/")
    sections = page.get_by_role("button", name="On this page", exact=True)
    sections.press("Enter")
    sheet = page.get_by_role("dialog", name="On this page")
    expect(sheet).to_be_focused()
    check(page, "section sheet", problems)
    expect(sections).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(sections).to_be_focused()
    expect(sections).to_have_attribute("aria-expanded", "false")
    page.get_by_role("link", name="Edit organization").click()
    page.get_by_role("dialog").get_by_role("button", name="Save changes").wait_for()
    check(page, "form dialog", problems)

    page.context.clear_cookies()
    sign_in(page, "demo_supervisor", demo.password)
    for url in ("/access-review/reviews/", "/access-review/reviews/schedule/staff/"):
        page.goto(url)
        check(page, url, problems)

    page.context.clear_cookies()
    sign_in(page, "demo_client", demo.password)
    page.goto("/portal/")
    check(page, "/portal/", problems)
    page.goto("/portal/notices/")
    check(page, "/portal/notices/", problems)

    assert not problems, "\n".join(problems)


# Every list page of the frame (one with a filter toolbar). Add a list here when you add one.
LISTS = [
    "/continuity/",
    "/continuity/exercises/",
    "/agreements/",
    "/agreements/clients/{clinic}/",
    "/portal/instructions/",
    "/lab/ticket-email/held/",
    "/privacy/requests/",
    "/privacy/disclosures/",
    "/privacy/incidents/",
    "/quality/service-risks/",
    "/quality/proficiency/",
    "/quality/indicators/",
    "/audits/assessments/",
    "/equipment/",
    "/inventory/",
    "/checklists/",
    "/management-reviews/",
    "/management-reviews/actions/",
    "/documents/changes/",
    "/validation/",
    "/validation/reviews/",
    "/clients/",
    "/teams/",
    "/teams/{logistics}/supply-stock/",
    "/setup/categories/",
    "/setup/reply-templates/",
    "/setup/ticket-tags/",
    "/client-notices/",
    "/setup/problem-reasons/",
    "/setup/locations/certificates/",
    "/lab/announcements/",
    "/lab/security/reasons/",
    "/quality/nonconformances/",
    "/quality/actions/",
    "/audit-review/changes/",
    "/audit-review/access/",
    "/audit-review/assistants/",
    "/audit-review/inbound/",
    "/audit-review/sign-ins/",
    "/audit-review/people/",
    "/audit-review/uses/",
    "/documents/",
    "/documents/to-read/",
    "/training/",
    "/training/people/",
    "/training/competency/",
    "/training/declarations/",
    "/training/people/{attendee}/",
    "/approvals/to-decide/",
    "/task-work/",
    "/due/",
]
# Lists opened by another account than demo_admin: the audit review needs its capability, which
# the demonstration gives demo_supervisor. They have no search box, and only People sorts.
LIST_ACCOUNTS = {url: "demo_supervisor" for url in LISTS if url.startswith("/audit-review/")}
UNSORTED = (set(LIST_ACCOUNTS) - {"/audit-review/people/"}) | {"/teams/", "/setup/categories/"}
NO_SEARCH = set(LIST_ACCOUNTS) | {
    "/setup/categories/",
    "/due/",
    "/setup/locations/certificates/",
    "/lab/ticket-email/held/",
}
LIST_ACCOUNTS["/portal/instructions/"] = "demo_client"
LIST_ACCOUNTS["/lab/ticket-email/held/"] = "demo_supervisor"
# To read lists the signed-in person's own requests: client services is asked to read the privacy
# policy. It has a search box and sorts like the others.
LIST_ACCOUNTS["/documents/to-read/"] = "demo_client_services"
LIST_ACCOUNTS.update({url: "demo_supervisor" for url in LISTS if url.startswith("/privacy/")})
# The demonstration assigns these items to the technical account.
LIST_ACCOUNTS["/due/"] = "demo_technical"
LIST_ACCOUNTS["/management-reviews/actions/"] = "demo_technical"
LIST_ACCOUNTS["/approvals/to-decide/"] = LIST_ACCOUNTS["/task-work/"] = "demo_technical"
THUMBBAR = 64  # the phone bottom bar, --vr-thumbbar-height
SHEET = "Filter and sort"


def filter_button(page: Page):
    return page.get_by_role("button", name=re.compile(rf"^{SHEET}"))


def open_filter_sheet(page: Page):
    filter_button(page).click()
    sheet = page.get_by_role("dialog", name=SHEET)
    expect(sheet).to_be_visible()
    expect(sheet).not_to_have_class(re.compile(r"\bshowing\b"))  # opened; focus has moved in
    expect(sheet).to_be_focused()
    return sheet


def record_inbound_read():
    """Exercise a populated inbound list without connecting the demo to a real system."""
    from datetime import timedelta

    from django.utils import timezone

    from accounts.models import User
    from inbound.models import Activity, Scope
    from inbound.services import connect, issue_token
    from links.models import ExternalSystem

    actor = User.objects.get(username="demo_admin")
    system = ExternalSystem.objects.create(key="layout-example", name="Example integration")
    connection = connect(actor=actor, system_id=system.pk)
    token, _ = issue_token(
        actor=actor,
        connection_id=connection.pk,
        scopes=[Scope.LINKS],
        expires_at=timezone.now() + timedelta(days=1),
    )
    Activity.objects.create(
        token=token,
        operation="capabilities",
        outcome=Activity.Outcome.READ,
        status=200,
        request_ref="layout-read",
    )


def post_announcement():
    """A row for the announcements list (the demo laboratory posts none)."""
    from django.utils import timezone

    from accounts.models import User
    from core.announcements import save_announcement
    from core.models import Announcement

    save_announcement(
        actor=User.objects.get(username="demo_admin"),
        instance=Announcement(
            title="Synthetic maintenance notice",
            body="The portal restarts on Sunday.",
            show_to_staff=True,
            starts_at=timezone.now(),
        ),
    )


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_list_rows_come_first_behind_one_filter_and_sort_button(
    page: Page, demo: Lab, phone, settings, monkeypatch
):
    """Owner requirement: on a phone the rows come first. The toolbar and the sort row collapse
    behind one "Filter and sort" button that opens a bottom sheet holding the whole toolbar and
    the sort links."""
    from accounts.models import User
    from assistants.models import Activity
    from clients.models import Client
    from teams.models import Team

    clinic = Client.objects.get(account_number="EXCLIN").pk
    logistics = Team.objects.get(slug="logistics").pk
    post_announcement()
    record_inbound_read()
    seed_mail_pages(settings, monkeypatch)
    # A fresh demo has no connected assistants. Exercise the populated list in isolation.
    reviewer = User.objects.get(username="demo_supervisor")
    Activity.objects.create(
        account=reviewer,
        actor=reviewer,
        client_name="Example assistant",
        action=Activity.Action.REFUSAL,
        outcome=Activity.Outcome.DENIED,
    )
    attendee = User.objects.get(username="demo_client_services").pk
    page.set_viewport_size(phone)
    signed_in = None
    problems = []
    for url in LISTS:
        account = LIST_ACCOUNTS.get(url, "demo_admin")
        if account != signed_in:
            page.context.clear_cookies()
            sign_in(page, account, demo.password)
            signed_in = account
            if url.startswith("/audit-review/"):  # ensure Access records has a row
                from desk.models import ServiceRequest

                page.goto(f"/requests/{ServiceRequest.objects.order_by('pk').first().pk}/")
        page.goto(url.format(attendee=attendee, clinic=clinic, logistics=logistics))
        if url == "/training/people/{attendee}/":
            # This record opens on personnel details. Use the section link to reach its list.
            page.get_by_role("button", name="On this page", exact=True).press("Enter")
            sections = page.get_by_role("dialog", name="On this page")
            expect(sections).to_be_focused()
            sections.get_by_role("link", name="Training and acknowledgements", exact=True).press(
                "Enter"
            )
            expect(page.locator("#training-heading")).to_be_focused()
        tables = page.locator("table.vr-table")
        table = (
            tables.first if url in UNSORTED else tables.filter(has=page.locator("thead .vr-sort"))
        )
        row = table.locator("tbody tr").first
        expect(row).to_be_visible()
        # The first row starts in the first screen, above the thumb bar, with its title showing.
        top = row.bounding_box()["y"]
        if top > phone["height"] - THUMBBAR - 80:
            problems.append(f"{url}: first row starts at {top:.0f}px of {phone['height']}px")
        check(page, url, problems)

        button = filter_button(page)
        expect(button).to_be_visible()
        expect(button).to_have_attribute("aria-expanded", "false")
        assert button.bounding_box()["height"] >= 44, url
        # The toolbar, its search box and the table's own sort chips are out of the way.
        expect(grid_search(page, re.compile("^Filter"))).to_be_hidden()
        if url not in UNSORTED:  # the head holds the sort chips, which the sheet copies
            expect(table.locator("thead")).to_be_hidden()
        summary = page.locator(".vr-filter-summary")
        expect(summary).to_contain_text("No filters")

        sheet = open_filter_sheet(page)
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(sheet.get_by_role("button", name="Apply")).to_be_visible()
        box = sheet.bounding_box()
        assert box["y"] >= phone["height"] * 0.1, f"{url}: sheet taller than 85% of the screen"
        assert box["y"] + box["height"] >= phone["height"] - 1, f"{url}: sheet not at the bottom"
        check(page, f"{url} filter sheet", problems)
        if url in UNSORTED:
            expect(sheet.get_by_role("heading", name="Sort by")).to_be_hidden()
            sheet.get_by_role("button", name=f"Close {SHEET}").click()
            expect(sheet).to_be_hidden()
            continue
        if url not in NO_SEARCH:
            expect(sheet.get_by_role("searchbox")).to_be_visible()
        expect(sheet.get_by_role("heading", name="Sort by")).to_be_visible()

        # Choosing a sort reloads the list sorted, and the summary says so.
        chips = sheet.locator(".vr-sort-chips a")
        if url == "/due/":
            # The date is the only sortable field. Choosing it reverses the order.
            expect(chips).to_have_count(1)
            chip = chips.first
            label = "Date"
            expect(chip).to_have_attribute("data-vr-sort-direction", "ascending")
        else:
            assert chips.count() >= 2, url
            chip = sheet.locator(".vr-sort-chips a:not([aria-current])").first
            label = chip.inner_text().strip()
        chip.click()
        expect(page).to_have_url(re.compile(r"[?&]sort="))
        expect(page.locator(".vr-filter-summary")).to_contain_text(f"Sorted by {label}")
        expect(page.locator(".vr-filter-summary")).to_contain_text("No filters")
        sheet = open_filter_sheet(page)
        current = sheet.locator(".vr-sort-chips a[aria-current]")
        expect(current).to_have_text(re.compile(label))
        if url == "/due/":
            expect(current).to_have_attribute("data-vr-sort-direction", "descending")

        # Close returns focus to the button, by the Close button and by Escape.
        sheet.get_by_role("button", name=f"Close {SHEET}").click()
        expect(sheet).to_be_hidden()
        expect(filter_button(page)).to_be_focused()
        expect(filter_button(page)).to_have_attribute("aria-expanded", "false")
        open_filter_sheet(page)
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog", name=SHEET)).to_be_hidden()
        expect(filter_button(page)).to_be_focused()
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_filter_summary_and_count_follow_the_active_filters(page: Page, demo: Lab, phone):
    page.set_viewport_size(phone)
    sign_in(page, "demo_admin", demo.password)
    page.goto("/clients/?active=yes&contacts=none")
    button = filter_button(page)
    expect(button).to_contain_text("2 active")
    summary = page.locator(".vr-filter-summary")
    expect(summary).to_contain_text("Status: Active")
    # The chips row gives way to the summary; the sheet keeps Clear all.
    expect(page.locator(".vr-chips")).to_be_hidden()
    sheet = open_filter_sheet(page)
    sheet.get_by_role("link", name="Clear all").click()
    expect(page).to_have_url(re.compile(r"/clients/$"))
    expect(page.locator(".vr-filter-summary")).to_contain_text("No filters")
    # One line, cut with an ellipsis rather than wrapping.
    height = page.locator(".vr-filter-summary").bounding_box()["height"]
    assert height < 30, height


def colour(page: Page, selector: str, prop: str) -> tuple:
    value = page.locator(selector).first.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)
    return tuple(int(part) for part in re.findall(r"\d+", value)[:3])


def test_filter_sheet_in_every_view(page: Page, demo: Lab, view: View):
    """The journey in {desktop 1366, phone 390} x {light, dark}: on a desktop the toolbar is
    inline as ever and no sheet is offered; on a phone the sheet opens and stays legible."""
    sign_in(page, "demo_admin", demo.password)
    page.goto("/clients/")
    search = grid_search(page, re.compile("^Filter"))
    if not view.phone:
        expect(search).to_be_visible()
        expect(filter_button(page)).to_be_hidden()
        expect(page.locator(".vr-grid-sheet .vr-sheet-header")).to_be_hidden()
        expect(page.locator("table.vr-table > thead")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
        return
    sheet = open_filter_sheet(page)
    expect(sheet.get_by_role("searchbox")).to_be_visible()
    sheet_bg = colour(page, ".vr-grid-sheet", "backgroundColor")
    for selector, background in (
        (".vr-sheet-title", sheet_bg),
        (".vr-sheet-section-title", sheet_bg),
        (
            ".vr-sort-chips a:not([aria-current])",
            colour(page, ".vr-sort-chips a:not([aria-current])", "backgroundColor"),
        ),
        (
            ".vr-sort-chips a[aria-current]",
            colour(page, ".vr-sort-chips a[aria-current]", "backgroundColor"),
        ),
    ):
        ratio = contrast_ratio(colour(page, selector, "color"), background)
        assert ratio >= 4.5, f"{view.theme}: {selector} {ratio:.2f}:1"
    sheet.get_by_role("button", name=f"Close {SHEET}").click()
    page.goto("/clients/?active=yes&contacts=none")
    summary = contrast_ratio(
        colour(page, ".vr-filter-summary", "color"),
        colour(page, ".vr-table-card", "backgroundColor"),
    )
    assert summary >= 4.5, f"{view.theme}: filter summary {summary:.2f}:1"
    badge = contrast_ratio(
        colour(page, ".vr-filter-count", "color"),
        colour(page, ".vr-filter-count", "backgroundColor"),
    )
    assert badge >= 4.5, f"{view.theme}: count badge {badge:.2f}:1"
