"""Work synthetic supplier and client agreements through their staff entry points.

Pass --screenshots-dir .local/agreement-shots to capture the new surfaces in both themes
at 360, 430 and 1280 pixels.
"""

import re
import secrets
from datetime import timedelta
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import contrast_failures, field, make_user, native_select, pick, theme_samples
from playwright.sync_api import expect
from test_checklists import open_dialog, submit, switch_account
from test_documentation import help_article

from attachments.inspection import inspect_bytes
from clients.services import create_client
from core.lookups import staff_label
from core.models import Lab
from core.modules import set_enabled
from documents.sample import text_pdf
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory

pytestmark = pytest.mark.django_db(transaction=True)

SUPPLIER_NAME = "Example Dispatch Partners"
SUPPLIER_AGREEMENT_TITLE = "Courier service terms"
CLIENT_AGREEMENT_TITLE = "Client contact agreement"
EVALUATION = "Confirmed the dispatch contact and service hours."
SUPPLIER_EDIT_REASON = "The dispatch desk completed its evaluation."
RETIRE_REASON = "The office arranged a different courier service."
AGREEMENT_EDIT_REASON = "The client supplied a corrected contact page."
REVIEW_NOTE = "The recorded contacts match the dispatch directory."
END_REASON = "The client switched to a single point of contact."

ORIGINAL = text_pdf(["Synthetic example, first copy"])
REPLACEMENT = text_pdf(["Synthetic example, replacement copy"])
AGREEMENT_NUMBER = re.compile(r"^AGR-\d{6}$")
SCREENSHOT_VIEWS = [(width, theme) for width in (360, 430, 1280) for theme in ("light", "dark")]


@pytest.fixture
def agreement_staff(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    password = secrets.token_urlsafe(20)
    admin = make_user("agreement-setup", password, "admin")
    supervisor = make_user("supplier-supervisor", password, "supervisor")
    manager = make_user("agreement-manager", password, "account_manager")
    reviewer = make_user("agreement-reviewer", password, "technical")
    reviewer.first_name, reviewer.last_name = "Riley", "Evans"
    reviewer.save(update_fields=["first_name", "last_name"])
    Lab.objects.create(name="Example Dispatch Laboratory")
    PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)
    set_enabled(
        actor=admin,
        key="agreements",
        enabled=True,
        expected_revision=0,
        reason="Set up the example dispatch desk.",
    )
    client = create_client(
        actor=manager, name="Example Water Utility", account_number="EXWATER", country="US"
    )
    return password, supervisor, manager, reviewer, client


@pytest.fixture
def capture(page, width, theme, pytestconfig):
    viewport = {"width": width, "height": 900}
    output = pytestconfig.getoption("--screenshots-dir") if width == 1280 else None
    issues = []
    page.set_viewport_size(viewport)
    page.emulate_media(color_scheme=theme)

    def take(name, dialog=None, *, reveal=None):
        for shot_width, shot_theme in SCREENSHOT_VIEWS if output else [(width, theme)]:
            if output:
                page.set_viewport_size({"width": shot_width, "height": 900})
                page.emulate_media(color_scheme=shot_theme)
            expect(page.locator("html")).to_have_attribute("data-bs-theme", shot_theme)
            case = f"agreements-{name}-{shot_width}-{shot_theme}"
            if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                issues.append(f"{case} has horizontal page overflow")
            if dialog is not None and dialog.locator(".modal-body").evaluate(
                "el => el.scrollWidth > el.clientWidth + 1"
            ):
                issues.append(f"{case} has horizontal dialog overflow")
            issues.extend(f"{case} {issue}" for issue in contrast_failures(theme_samples(page)))
            if reveal is not None:
                reveal.scroll_into_view_if_needed()
            if output:
                page.screenshot(path=Path(output) / f"{case}.png", animations="disabled")
        if output:
            page.set_viewport_size(viewport)
            page.emulate_media(color_scheme=theme)

    yield take
    assert not issues, "\n".join(issues)


def heading(page, name):
    return page.get_by_role("heading", name=name, level=1, exact=True)


def region(page, name):
    return page.get_by_role("region", name=name, exact=True)


def link(scope, name):
    return scope.get_by_role("link", name=name, exact=True)


def main_link(page, name):
    return link(page.get_by_role("main"), name)


def check_help(page, dialog, article_id, wording, capture=None):
    help_button = dialog.get_by_role("button", name="Help", exact=True)
    help_button.press("Enter")
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", article_id)
    expect(article).to_contain_text(wording)
    if capture is not None:
        capture("review-help", dialog)
    page.get_by_role("button", name="Close documentation").press("Enter")
    expect(article).to_be_hidden()
    expect(help_button).to_be_focused()


def attach(dialog, name, content):
    dialog.locator('input[type="file"]').set_input_files(
        {"name": name, "mimeType": "application/pdf", "buffer": content}
    )


def download(page, agreement, stored, expected):
    url = reverse("agreements:download", args=[agreement.pk, stored.pk])
    download_link = region(page, "Files").locator(f'a[href="{url}"]')
    with page.expect_download() as pending:
        download_link.press("Enter")
    received = pending.value
    assert received.suggested_filename == f"agreement-{agreement.pk}-file-{stored.pk}.pdf"
    assert received.path().read_bytes() == expected


def check_history(page, *reasons):
    main_link(page, "Record history").press("Enter")
    expect(heading(page, "Record history")).to_be_visible()
    for reason in reasons:
        expect(page.get_by_role("main")).to_contain_text(reason)


def find_reviewer(dialog, reviewer):
    reviewer_control = dialog.get_by_role("combobox", name=re.compile(r"^Reviewer\b"))
    reviewer_control.press("ArrowDown")
    search = dialog.get_by_role("textbox", name="Filter options")
    expect(search).to_be_focused()
    search.fill(reviewer.first_name)
    option = dialog.get_by_role("option", name=staff_label(reviewer), exact=True)
    expect(option).to_be_visible()
    search.press("ArrowDown")
    expect(option).to_have_attribute("aria-selected", "true")
    search.press("Enter")
    expect(native_select(reviewer_control)).to_have_value(str(reviewer.pk))


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (360, "dark")])
def test_register_evaluate_attach_and_retire_supplier(page, agreement_staff, width, capture):
    from agreements.models import Agreement, Supplier

    password, supervisor, manager, _, _ = agreement_staff
    today = timezone.localdate()
    switch_account(page, supervisor.username, password)
    navigation = page.locator("#vr-nav")
    if width < 576:
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).press("Enter")
        expect(navigation).to_be_focused()
    link(navigation, "Suppliers").press("Enter")
    expect(heading(page, "Suppliers")).to_be_visible()

    opener = main_link(page, "Register supplier")
    dialog = open_dialog(page, opener, "Register supplier")
    expect(dialog).to_have_accessible_name("Register supplier")
    expect(field(dialog, "Name")).to_be_focused()
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    dialog = open_dialog(page, opener, "Register supplier")
    check_help(page, dialog, "agreements-supplier-form", "Evaluation notes")
    field(dialog, "Name").fill(SUPPLIER_NAME)
    pick(field(dialog, "Kind"), "service")
    field(dialog, "Service").fill("Courier pickup coordination")
    capture("register-supplier", dialog)
    submit(dialog, "Register supplier")
    expect(dialog).to_be_hidden()
    supplier = Supplier.objects.get(name=SUPPLIER_NAME)
    expect(heading(page, SUPPLIER_NAME)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("Pending")

    page.goto(reverse("agreements:list"))
    expect(main_link(page, supplier.number)).to_be_visible()
    capture("suppliers")
    main_link(page, supplier.number).press("Enter")
    expect(heading(page, SUPPLIER_NAME)).to_be_visible()

    dialog = open_dialog(page, main_link(page, "Edit supplier"), "Save changes")
    pick(field(dialog, "Approval"), "approved")
    field(dialog, "Certificate number").fill("EX-1234")
    field(dialog, "Evaluation notes").fill(EVALUATION)
    field(dialog, "Reason").fill(SUPPLIER_EDIT_REASON)
    submit(dialog, "Save changes")
    evaluated = field(dialog, "Evaluated on")
    expect(evaluated).to_have_attribute("aria-invalid", "true")
    expect(evaluated).to_be_focused()
    expect(field(dialog, "Evaluation notes")).to_have_value(EVALUATION)
    capture("supplier-evaluation-validation", dialog)
    evaluated.fill(today.isoformat())
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("main")).to_contain_text("Approved")
    details = region(page, "Supplier details")
    expect(details).to_contain_text(EVALUATION)
    expect(details).to_contain_text("EX-1234")
    capture("evaluated-supplier")

    supplier_url = reverse("agreements:supplier", args=[supplier.pk])
    related = region(page, "Agreements")
    dialog = open_dialog(page, link(related, "Add agreement"), "Add agreement")
    expect(field(dialog, "Title")).to_be_focused()
    expect(dialog.get_by_label("Reviewer", exact=True)).to_have_count(0)
    field(dialog, "Title").fill(SUPPLIER_AGREEMENT_TITLE)
    field(dialog, "Starts on").fill(today.isoformat())
    attach(dialog, "courier-terms.pdf", ORIGINAL)
    capture("add-supplier-agreement", dialog)
    submit(dialog, "Add agreement")
    expect(dialog).to_be_hidden()
    agreement = Agreement.objects.get(supplier=supplier, title=SUPPLIER_AGREEMENT_TITLE)
    expect(heading(page, agreement.number)).to_be_visible()
    stored = agreement.files.get()
    download(page, agreement, stored, ORIGINAL)
    expect(main_link(page, "Record review")).to_have_count(0)

    page.goto(supplier_url)
    expect(link(related, agreement.number)).to_be_visible()
    dialog = open_dialog(page, main_link(page, "Retire supplier"), "Retire supplier")
    field(dialog, "Reason").fill(RETIRE_REASON)
    submit(dialog, "Retire supplier")
    expect(dialog).to_be_hidden()
    expect(heading(page, SUPPLIER_NAME)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("Retired")
    expect(link(related, "Add agreement")).to_have_count(0)
    expect(link(related, agreement.number)).to_be_visible()
    capture("retired-supplier", reveal=related.get_by_role("heading"))
    check_history(page, SUPPLIER_EDIT_REASON, RETIRE_REASON)
    assert not page.console_errors, "\n".join(page.console_errors)

    switch_account(page, manager.username, password)
    expect(
        page.locator("#vr-nav").get_by_role(
            "link", name="Suppliers", exact=True, include_hidden=True
        )
    ).to_have_count(0)
    for url in (
        supplier_url,
        reverse("agreements:detail", args=[agreement.pk]),
        reverse("agreements:download", args=[agreement.pk, stored.pk]),
    ):
        assert page.goto(url).status in (403, 404)


def add_client_agreement(page, client, reviewer, today, capture):
    from agreements.models import Agreement

    page.goto(reverse("clients:client-detail", args=[client.pk]))
    opener = link(region(page, "Agreements"), "Add agreement")
    dialog = open_dialog(page, opener, "Add agreement")
    expect(dialog).to_have_accessible_name("Add agreement")
    expect(field(dialog, "Title")).to_be_focused()
    check_help(page, dialog, "agreements-agreement-form", "Review due")
    field(dialog, "Title").fill(CLIENT_AGREEMENT_TITLE)
    field(dialog, "Starts on").fill(today.isoformat())
    find_reviewer(dialog, reviewer)
    attach(dialog, "client-contact.pdf", ORIGINAL)
    submit(dialog, "Add agreement")
    due = field(dialog, "Review due on")
    expect(due).to_have_attribute("aria-invalid", "true")
    expect(due).to_be_focused()
    expect(field(dialog, "Title")).to_have_value(CLIENT_AGREEMENT_TITLE)
    expect(native_select(field(dialog, "Reviewer"))).to_have_value(str(reviewer.pk))
    capture("client-agreement-validation", dialog)
    due.fill((today + timedelta(days=2)).isoformat())
    attach(dialog, "client-contact.pdf", ORIGINAL)
    submit(dialog, "Add agreement")
    expect(dialog).to_be_hidden()
    agreement = Agreement.objects.get(client=client, title=CLIENT_AGREEMENT_TITLE)
    expect(heading(page, agreement.number)).to_be_visible()
    return agreement


def replace_file(page, agreement, capture):
    dialog = open_dialog(page, main_link(page, "Edit agreement"), "Save changes")
    expect(field(dialog, "Title")).to_have_value(CLIENT_AGREEMENT_TITLE)
    field(dialog, "Reason for change").fill(AGREEMENT_EDIT_REASON)
    attach(dialog, "client-contact-updated.pdf", REPLACEMENT)
    submit(dialog, "Save changes")
    expect(dialog).to_be_hidden()
    expect(heading(page, agreement.number)).to_be_visible()
    files = region(page, "Files")
    expect(files).to_contain_text("Current")
    expect(files).to_contain_text("Earlier")
    capture("agreement-files", reveal=files.get_by_role("heading"))
    return agreement.files.latest("pk")


def review_agreement(page, agreement, current, today, capture):
    dialog = open_dialog(page, main_link(page, "Record review"), "Record review")
    check_help(page, dialog, "agreements-agreement-review", "End recommended", capture)
    field(dialog, "Reviewed on").fill(today.isoformat())
    pick(field(dialog, "Outcome"), "accepted")
    field(dialog, "Note").fill(REVIEW_NOTE)
    field(dialog, "Next review due on").fill((today + timedelta(days=10)).isoformat())
    submit(dialog, "Record review")
    expect(dialog).to_be_hidden()
    expect(heading(page, agreement.number)).to_be_visible()
    reviews = region(page, "Reviews")
    expect(reviews).to_contain_text("Accepted")
    expect(reviews).to_contain_text(REVIEW_NOTE)
    expect(link(reviews, f"File {current.pk}")).to_have_attribute(
        "href", reverse("agreements:download", args=[agreement.pk, current.pk])
    )
    capture("reviewed-agreement", reveal=reviews.get_by_role("heading"))


def add_other_client_agreements(manager, client, today):
    from agreements.services import create

    for index in range(1, 6):
        create(
            actor=manager,
            client=client,
            expected_revision=client.revision,
            title=f"Dispatch contact terms {index}",
            starts_on=today,
            reviewer=manager,
            review_due_on=today + timedelta(days=index),
            files=[inspect_bytes("dispatch-contact.pdf", ORIGINAL)],
        )


@pytest.mark.parametrize(("width", "theme"), [(1280, "light"), (360, "dark")])
def test_client_agreement_file_versions_review_and_end(page, agreement_staff, capture):
    password, supervisor, manager, reviewer, client = agreement_staff
    today = timezone.localdate()
    client_url = reverse("clients:client-detail", args=[client.pk])
    switch_account(page, manager.username, password)
    agreement = add_client_agreement(page, client, reviewer, today, capture)
    original = agreement.files.get()
    download(page, agreement, original, ORIGINAL)
    expect(main_link(page, "Record review")).to_have_count(0)
    current = replace_file(page, agreement, capture)
    add_other_client_agreements(manager, client, today)

    page.goto(client_url)
    panel = region(page, "Agreements")
    expect(panel.get_by_role("link", name=AGREEMENT_NUMBER)).to_have_count(5)
    assert panel.locator(".vr-table-wrap").evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (
        "The client agreement summary needs horizontal scrolling."
    )
    capture("client-agreements", reveal=panel.get_by_role("heading"))
    link(panel, "All agreements").press("Enter")
    expect(heading(page, "Agreements")).to_be_visible()
    expect(page.get_by_role("main").get_by_role("link", name=AGREEMENT_NUMBER)).to_have_count(6)
    capture("client-agreements-list")

    switch_account(page, reviewer.username, password)
    page.goto(client_url)
    expect(link(panel, "Add agreement")).to_have_count(0)
    expect(link(panel, "All agreements")).to_have_count(0)
    expect(panel.get_by_role("link", name=AGREEMENT_NUMBER)).to_have_count(1)
    link(panel, agreement.number).press("Enter")
    expect(heading(page, agreement.number)).to_be_visible()
    expect(main_link(page, "Edit agreement")).to_have_count(0)
    expect(main_link(page, "End agreement")).to_have_count(0)
    download(page, agreement, current, REPLACEMENT)
    download(page, agreement, original, ORIGINAL)
    review_agreement(page, agreement, current, today, capture)
    check_history(page, AGREEMENT_EDIT_REASON)

    switch_account(page, manager.username, password)
    agreement_url = reverse("agreements:detail", args=[agreement.pk])
    page.goto(agreement_url)
    dialog = open_dialog(page, main_link(page, "End agreement"), "End agreement")
    field(dialog, "Reason for ending").fill(END_REASON)
    submit(dialog, "End agreement")
    expect(dialog).to_be_hidden()
    expect(heading(page, agreement.number)).to_be_visible()
    expect(page.get_by_role("main")).to_contain_text("Ended")
    expect(main_link(page, "End agreement")).to_have_count(0)
    capture("ended-agreement")
    check_history(page, AGREEMENT_EDIT_REASON, END_REASON)
    assert not page.console_errors, "\n".join(page.console_errors)

    switch_account(page, supervisor.username, password)
    page.goto(client_url)
    expect(panel).to_have_count(0)
    assert page.goto(agreement_url).status in (403, 404)
    assert page.goto(reverse("agreements:download", args=[agreement.pk, original.pk])).status in (
        403,
        404,
    )
