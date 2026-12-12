"""Browser checks adopted from the first review of trend rules: help, forms and Cancel, the CAPA
Trends panel, the Rule filter, the rules page on a phone, long rule names and an invalid filter.
Named to sort after test_workflow_trends.py, whose helpers it uses, so the browser jobs' split by
file keeps every earlier file where it was."""

import re
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import sign_in
from playwright.sync_api import expect
from test_documentation import help_article
from test_workflow_trends import form_of, raise_records, sideways, user

from nonconformance import trends
from nonconformance.models import Trend, TrendRule

pytestmark = pytest.mark.django_db(transaction=True)


def path(route, *ids):
    return reverse(f"nonconformance:{route}", args=ids)


def waiting():
    return Trend.objects.select_related("rule").get(decision="")


def read_help(page, surface, route):
    surface.locator("[data-vr-documentation-toggle]:visible").first.click()
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", f"nonconformance-{route}")
    expect(article.get_by_text("Common tasks", exact=True).first).to_be_visible()
    page.get_by_role("button", name="Close documentation", exact=True).click()


def test_help_forms_and_cancel_on_the_trend_and_its_rule(page, demo, view):
    trend = waiting()
    sign_in(page, "demo_supervisor", demo.password)
    problems = []
    for parent, parent_ids, forms in (
        ("trend-list", [], ()),
        (
            "trend-rules",
            [],
            (
                ("trend-rule-create", [], "Save rule"),
                ("trend-rule-edit", [trend.rule_id], "Save changes"),
                ("trend-rule-retire", [trend.rule_id], "Retire rule"),
            ),
        ),
        (
            "trend-detail",
            [trend.pk],
            (
                ("trend-capa", [trend.pk], "Start a CAPA"),
                ("trend-decision", [trend.pk], "Record decision"),
            ),
        ),
    ):
        parent_path = path(parent, *parent_ids)
        page.goto(parent_path)
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        read_help(page, page, parent)
        sideways(page, parent, problems)
        for route, ids, submit in forms:
            opener = page.locator(f'a[href="{path(route, *ids)}"]:visible').first
            opener.click()
            form = form_of(page, submit)
            read_help(page, form, route)
            sideways(page, route, problems)
            cancel = form.get_by_role("link", name="Cancel", exact=True)
            expect(cancel).to_have_attribute("href", re.compile(re.escape(parent_path) + "$"))
            cancel.click()
            expect(form).to_be_hidden()
            expect(page).to_have_url(re.compile(re.escape(parent_path) + "$"))
            expect(opener).to_be_focused()
    assert not page.console_errors
    assert not problems, "\n".join(problems)


def test_capa_panel_records_opened_and_linked_trends_but_no_automatic_nc_links(page, demo, view):
    actor = user("supervisor")
    first = waiting()
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=actor,
        trend=first,
        expected_revision=first.revision,
        title="Synthetic review of repeat findings",
        problem="Review the two trends together.",
    )
    _, (second,) = trends.create_rule(
        actor=actor,
        name="Synthetic second group",
        sources=[],
        grouping="all",
        period_days=365,
        threshold=2,
    )
    trends.link_capa(
        reason="The existing plan addresses the trend.",
        actor=actor,
        trend=second,
        expected_revision=second.revision,
        capa=capa,
    )
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("capa-detail", capa.pk))
    panel = page.locator("section[aria-labelledby=trends-heading]")
    expect(panel.locator(".card-header .vr-count")).to_contain_text("2")
    rows = panel.locator("tbody tr")
    assert rows.count() == 2
    for index, (trend, decision) in enumerate(
        ((first, "CAPA opened"), (second, "Linked to a CAPA"))
    ):
        row = rows.nth(index)
        expect(row.get_by_role("link", name=trend.number)).to_have_attribute(
            "href", path("trend-detail", trend.pk)
        )
        expect(row).to_contain_text(trend.rule_name)
        expect(row).to_contain_text(f"{trend.count} counted together")
        # Below 1366px the secondary Decided column is intentionally hidden on the CAPA.
        if not view.phone:
            decided_cell = row.locator("td").last
            expect(decided_cell).to_be_visible()
            expect(decided_cell).to_contain_text(decision)
    expect(page.locator("#nonconformances-heading + .vr-count")).to_contain_text("0")
    read_help(page, page, "capa-detail")
    problems = []
    sideways(page, "CAPA with two trends", problems)
    assert not problems, "\n".join(problems)
    rows.first.get_by_role("link", name=first.number).click()
    expect(page.locator("#decision-heading")).to_be_visible()
    expect(page.get_by_role("link", name=capa.number)).to_be_visible()
    assert not page.console_errors


def test_rule_waiting_count_opens_its_waiting_trends(page, demo, view):
    trend = waiting()
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-rules"))
    row = page.locator("table tbody tr").filter(has_text=trend.rule_name)
    waiting_link = row.locator(f'a[href="{path("trend-list")}?rule={trend.rule_id}"]')
    assert waiting_link.is_visible(), "The rule's Waiting link is hidden"
    waiting_link.click()
    expect(page.get_by_role("link", name=trend.number)).to_be_visible()
    assert not page.console_errors


def test_filter_summary_names_the_selected_rule(page, demo, view):
    trend = waiting()
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"{path('trend-list')}?rule={trend.rule_id}")
    summary = page.locator(".vr-filter-summary" if view.phone else ".vr-chips")
    expect(summary).to_be_visible()
    expect(page.get_by_role("link", name=trend.number)).to_be_visible()
    assert trend.rule_name in summary.inner_text()


def test_rule_changed_back_to_its_original_threshold_still_discloses_change(page, demo):
    trend = waiting()
    rule = trend.rule
    for threshold in (rule.threshold + 1, rule.threshold):
        rule, _ = trends.change_rule(
            actor=user("supervisor"),
            rule=rule,
            expected_revision=rule.revision,
            name=rule.name,
            period_days=rule.period_days,
            threshold=threshold,
            reason="Synthetic threshold review.",
        )
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-detail", trend.pk))
    facts = page.locator("section[aria-labelledby=reached-heading]")
    expect(facts).to_contain_text(f"{trend.threshold} or more")
    assert "The rule has changed since" in facts.inner_text()


def test_supported_rule_name_fits_the_trend_pages(page, demo, view):
    name = "ReceivingSOP" * 10  # a valid 120-character identifier in the laboratory's own text
    rule, (trend,) = trends.create_rule(
        actor=user("supervisor"),
        name=name,
        sources=[],
        grouping="all",
        period_days=365,
        threshold=2,
    )
    sign_in(page, "demo_supervisor", demo.password)
    problems = []
    for route, ids in (
        ("trend-detail", [trend.pk]),
        ("trend-rules", []),
        ("trend-list", []),
        ("trend-rule-edit", [rule.pk]),
        ("trend-rule-retire", [rule.pk]),
        ("trend-capa", [trend.pk]),
        ("trend-decision", [trend.pk]),
    ):
        page.goto(path(route, *ids))
        expect(page.get_by_text(name, exact=False).first).to_be_attached()
        size = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        if size > 0:
            problems.append(f"{route}: page extends {size}px beyond the viewport")
        dialog_body = page.locator("#vr-form-content:visible")
        if dialog_body.count():
            over = dialog_body.evaluate("el => el.scrollWidth - el.clientWidth")
            if over > 0:
                problems.append(f"{route}: form content scrolls sideways by {over}px")
        if route == "trend-detail":
            # Some browsers clip overflow at the shell. Measure the visible heading too.
            heading = page.get_by_role("heading", level=1)
            right = heading.evaluate("""el => {
                const r = document.createRange();
                r.selectNodeContents(el);
                return Math.round(r.getBoundingClientRect().right);
            }""")
            if right > view.viewport["width"] + 1:
                problems.append(
                    f"Trend heading ends at {right}px in a {view.viewport['width']}px viewport"
                )
    assert not problems, "\n".join(problems)


def test_reused_rule_name_is_distinguishable_in_the_rule_filter(page, demo):
    original = waiting().rule
    actor = user("supervisor")
    trends.retire_rule(
        actor=actor,
        rule=original,
        expected_revision=original.revision,
        reason="Revise the grouping.",
    )
    replacement, _ = trends.create_rule(
        actor=actor,
        name=original.name,
        sources=[],
        grouping="source",
        period_days=7,
        threshold=2,
    )
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-list"))
    page.get_by_role("button", name="More filters").click()
    field = page.locator('select[name="rule"]')
    options = [
        field.locator(f'option[value="{rule.pk}"]').inner_text() for rule in (original, replacement)
    ]
    assert options[0] != options[1], f"Identical Rule choices: {options}"


def test_without_javascript_forms_keep_their_breadcrumbs_and_cancel_destinations(new_context, demo):
    page = new_context(java_script_enabled=False).new_page()
    sign_in(page, "demo_supervisor", demo.password)
    trend = waiting()
    for route, ids, parent, submit in (
        ("trend-rule-create", [], path("trend-rules"), "Save rule"),
        ("trend-rule-edit", [trend.rule_id], path("trend-rules"), "Save changes"),
        ("trend-rule-retire", [trend.rule_id], path("trend-rules"), "Retire rule"),
        ("trend-capa", [trend.pk], path("trend-detail", trend.pk), "Start a CAPA"),
        ("trend-decision", [trend.pk], path("trend-detail", trend.pk), "Record decision"),
    ):
        page.goto(path(route, *ids))
        expect(page.locator("main").get_by_role("button", name=submit, exact=True)).to_be_visible()
        crumb = page.locator(f'.breadcrumb a[href="{parent}"]')
        expect(crumb).to_be_visible()
        cancel = page.get_by_role("link", name="Cancel", exact=True)
        expect(cancel).to_have_attribute("href", parent)
        cancel.click()
        expect(page).to_have_url(re.compile(re.escape(parent) + "$"))


def test_current_record_on_trend_page_preserves_the_original_group_and_search(page, demo):
    from test_workflow_trends import AREA, reach_trend

    from nonconformance import services

    trend = reach_trend()
    record = trends.counted_records(trend).first()
    services.update_details(
        actor=user("supervisor"),
        nc=record,
        expected_revision=record.revision,
        title="Corrected bench observation",
        description=record.description,
        source="equipment",
        severity=record.severity,
        area="Receiving counter",
        reason="Correct the synthetic instrument's location.",
    )
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-detail", trend.pk))
    facts = page.locator("section[aria-labelledby=reached-heading]")
    expect(facts).to_contain_text(AREA)
    records = page.locator("section[aria-labelledby=records-heading]")
    row = records.locator("tbody tr").filter(has_text=record.number)
    for value in ("Corrected bench observation", "Receiving counter", "Equipment"):
        expect(row).to_contain_text(value)
    expect(records).to_contain_text("Each record as it stands now")
    for term, found in ((AREA, True), ("Receiving counter", False)):
        page.goto(f"{path('trend-list')}?q={term}")
        assert page.get_by_role("link", name=trend.number).is_visible() is found


def test_invalid_rule_filter_explains_why_all_rows_are_hidden(page, demo):
    trend = waiting()
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-list"))
    expect(page.get_by_role("link", name=trend.number)).to_be_visible()
    page.goto(f"{path('trend-list')}?rule=999999")
    expect(page.get_by_text("These filters cannot be applied", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=trend.number)).to_have_count(0)
    message = page.locator("main .vr-empty").inner_text()
    assert "No trends are hidden" not in message


# ------------------------------------------------------------------------------ round 2


def area_trend(area, name="Round two receiving"):
    raise_records(area=area, count=2)
    _, reached = trends.create_rule(
        actor=user("supervisor"),
        name=name,
        sources=["internal"],
        grouping="area",
        period_days=7,
        threshold=2,
    )
    return next(trend for trend in reached if trend.group_area == area)


def test_group_fact_displays_the_spelling_and_spaces_of_the_oldest_area(page, demo):
    trend = area_trend("Annex   North")
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-detail", trend.pk))
    # Read visible text in the Group fact, excluding the separate Grouping fact.
    fact = page.locator('section[aria-labelledby="reached-heading"]').get_by_text(
        "Group", exact=True
    )
    value = fact.locator("xpath=following-sibling::dd")
    expect(value).to_be_visible()
    assert value.text_content().strip() == trend.group_area
    assert value.inner_text() == trend.group_area


def test_long_group_rule_and_reasons_fit_on_decided_retired_and_filtered_pages(page, demo, view):
    actor = user("supervisor")
    area = "West" * 20
    name = "ReceivingSOP" * 10
    note = "Inspection" * 200
    reached = area_trend(area, name)
    trends.record_no_capa(actor=actor, trend=reached, expected_revision=1, note=note)
    trends.retire_rule(actor=actor, rule=reached.rule, expected_revision=1, reason=note)
    second = area_trend(area, "SpecimenCode" * 10)
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=actor,
        trend=second,
        expected_revision=1,
        title="Investigate receiving",
        problem="Synthetic trend",
    )
    sign_in(page, "demo_technical", demo.password)
    pages = [
        ("capa-detail", path("capa-detail", capa.pk), "#trends-heading"),
        ("trend-detail", path("trend-detail", reached.pk), "#decision-heading"),
        ("trend-rules", path("trend-rules"), "#retired-heading"),
        ("trend-list", path("trend-list") + f"?show=decided&rule={reached.rule_id}", ".vr-table"),
    ]
    problems = []
    for route, address, marker in pages:
        page.goto(address)
        expect(page.locator(marker).first).to_be_visible()
        expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        excess = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        if route == "capa-detail":
            panel = page.locator('section[aria-labelledby="trends-heading"]')
            expect(panel).to_contain_text(second.rule_name)
            expect(panel).to_contain_text(area)
        if excess > 1:
            problems.append((route, excess))
    assert not problems, f"Horizontal overflow in pixels: {problems}"


# ------------------------------------------------------------------------------ round 3


def test_list_and_detail_show_the_identical_stored_area(page, demo, view):
    area = "Receiving   West"
    trend = area_trend(area)
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(path("trend-list") + f"?rule={trend.rule_id}")
    row = page.get_by_role("row").filter(has=page.get_by_role("link", name=trend.number))
    group = row.get_by_text(area, exact=True)
    expect(group).to_be_visible()
    assert group.inner_text() == area
    row.get_by_role("link", name=trend.number).click()
    fact = page.locator("section[aria-labelledby='reached-heading']").get_by_text(area, exact=True)
    assert fact.inner_text() == area


@pytest.mark.parametrize("surface", ["open-capa", "record-decision", "capa-panel"])
def test_decision_workflow_shows_the_same_group_as_the_trend(page, demo, surface):
    area = "Receiving   West"
    trend = area_trend(area)
    sign_in(page, "demo_supervisor", demo.password)
    if surface == "capa-panel":
        capa = trends.open_capa(
            reason="Follow up on the repeated incidents.",
            actor=user("supervisor"),
            trend=trend,
            expected_revision=trend.revision,
            title="Receiving review",
            problem="Review synthetic nonconformances.",
        )
        page.goto(path("capa-detail", capa.pk))
        fact = (
            page.locator("section[aria-labelledby='trends-heading'] tr")
            .filter(has=page.get_by_role("link", name=trend.number))
            .locator("td")
            .first
        )
    else:
        route = "trend-capa" if surface == "open-capa" else "trend-decision"
        page.goto(path(route, trend.pk))
        button = "Start a CAPA" if surface == "open-capa" else "Record decision"
        fact = form_of(page, button).locator(".vr-form-note").filter(has_text=trend.rule_name).first
    expect(fact).to_be_visible()
    assert area in fact.text_content()
    assert area in fact.inner_text(), fact.inner_text()


def test_rule_filter_option_labels_remain_distinct_for_an_imported_rule(page, demo):
    imported = TrendRule.objects.create(
        name="Any  rule",
        grouping="all",
        sources=[],
        period_days=7,
        threshold=2,
        created_by=user("supervisor"),
    )
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-list"))
    select = page.locator('select[name="rule"]')
    values = select.evaluate(
        "(el, pk) => Array.from(el.options).filter(opt => ['', pk].includes(opt.value))"
        ".map(opt => [opt.value, opt.label])",
        str(imported.pk),
    )
    assert len(values) == 2
    assert len({label for _, label in values}) == 2, f"Native Rule choices: {values}"


# ------------------------------------------------------------------------------ round 4


@pytest.mark.parametrize(
    "raw_name",
    ["Any \t  rule", "Any\u2003\u2003rule", "Any\u00a0\u00a0rule", "Freezer\u2003\u2003intake"],
    ids=["collapsible-ascii", "em-spaces", "nonbreaking-spaces", "standalone-name"],
)
def test_filter_displays_an_imported_name_as_a_native_option_would(page, demo, raw_name):
    rule = TrendRule.objects.create(
        name=raw_name,
        sources=[],
        grouping="all",
        period_days=7,
        threshold=2,
        created_by=user("supervisor"),
    )
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-list") + f"?rule={rule.pk}")
    select = page.locator('select[name="rule"]')
    native, placeholder, selected = select.evaluate(
        """(select, name) => [
            new Option(name).label,
            Array.from(select.options).find(option => option.value === '').label,
            select.selectedOptions[0].label
        ]""",
        raw_name,
    )
    expect(select).to_have_value(str(rule.pk))
    expected = f"{native} (1)" if native == placeholder else native
    assert selected == expected, (
        f"native={ascii(native)}, filter={ascii(selected)}, expected={ascii(expected)}"
    )


@pytest.mark.parametrize("grouping", ["area_source", "source", "all"])
def test_both_decision_forms_and_capa_show_the_complete_group_caption(page, demo, grouping):
    area = "Bay & Annex   West"
    raise_records(area=area, count=2)
    actor = user("supervisor")
    _, reached = trends.create_rule(
        actor=actor,
        name="Receiving confirmation",
        sources=["internal"],
        grouping=grouping,
        period_days=7,
        threshold=2,
    )
    trend = next(t for t in reached if grouping != "area_source" or t.group_area == area)
    suffix = {
        "area_source": f"in {area}, Found internally",
        "source": "in Found internally",
        "all": "counted together",
    }[grouping]
    caption = f"{trend.count} {suffix}"
    sign_in(page, "demo_supervisor", demo.password)
    for route, button in (("trend-capa", "Start a CAPA"), ("trend-decision", "Record decision")):
        page.goto(path(route, trend.pk))
        summary = form_of(page, button).locator(".vr-form-note").filter(has_text=trend.rule_name)
        assert summary.inner_text() == f"Trend {trend.number} {trend.rule_name}: {caption}"
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=actor,
        trend=trend,
        expected_revision=trend.revision,
        title="Receiving review",
        problem="Investigate synthetic records.",
    )
    page.goto(path("capa-detail", capa.pk))
    row = page.locator("section[aria-labelledby='trends-heading'] tbody tr").filter(
        has=page.get_by_role("link", name=trend.number)
    )
    assert row.locator("td").first.inner_text() == caption


# ------------------------------------------------------------------------------ round 5


def imported_rule(actor, name):
    return TrendRule.objects.create(
        name=name, sources=[], grouping="all", period_days=7, threshold=2, created_by=actor
    )


def retire(rule, actor):
    return trends.retire_rule(
        actor=actor, rule=rule, expected_revision=rule.revision, reason="Procedure replaced."
    )


def dates(rule):
    zone = timezone.get_default_timezone()
    written = timezone.localdate(rule.created_at, zone)
    retired = timezone.localdate(rule.retired_at, zone)
    return f" (written {written}, retired {retired})"


@pytest.mark.parametrize("retired", [False, True], ids=["active", "retired"])
def test_option_labels_match_chromium_for_each_whitespace_character(page, demo, retired):
    # Include the full set that Python's former whitespace split recognized, including
    # vertical tab, ASCII record separators, line and paragraph separators, and no-break spaces.
    characters = (
        "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
        + "".join(chr(value) for value in range(0x2000, 0x200B))
        + "\u2028\u2029\u202f\u205f\u3000"
    )
    supervisor = user("supervisor")
    originals = {}
    for char in characters:
        name = f" \t{char}Bay {ord(char):04X}{char}{char}West{char}\r\n"
        rule = imported_rule(supervisor, name)
        if retired:
            rule = retire(rule, supervisor)
        originals[str(rule.pk)] = name + (dates(rule) if retired else "")

    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-list"))
    select = page.locator('select[name="rule"]')
    differences = select.evaluate(
        """(select, originals) => {
            const options = new Map(Array.from(select.options, opt => [opt.value, opt.label]));
            return Object.entries(originals).flatMap(([id, original]) => {
                const expected = new Option(original).label;
                const actual = options.get(id);
                return actual === expected ? [] : [{original, expected, actual}];
            });
        }""",
        originals,
    )
    assert not differences, ascii(differences)


def test_any_rule_and_retired_labels_skip_numbers_already_taken_by_real_names(page, demo):
    actor = user("supervisor")
    instant = timezone.now()
    day = timezone.localdate(instant, timezone.get_default_timezone())
    retired_label = f"Intake bay (written {day}, retired {day})"
    with patch.object(timezone, "now", return_value=instant):
        reserved_any = imported_rule(actor, "Any rule (1)")
        first_any = imported_rule(actor, " Any\r\nrule ")
        second_any = imported_rule(actor, "Any\frule")
        nonbreaking_any = imported_rule(actor, "Any\u00a0rule")
        reserved_retired = imported_rule(actor, retired_label + " (1)")
        first_old = retire(imported_rule(actor, "\tIntake\rbay"), actor)
        second_old = retire(imported_rule(actor, "Intake \f bay\t"), actor)
        wide_old = retire(imported_rule(actor, "Intake\u2003\u2003bay\u00a0"), actor)

    expected = {
        "": "Any rule",
        str(reserved_any.pk): "Any rule (1)",
        str(first_any.pk): "Any rule (2)",
        str(second_any.pk): "Any rule (3)",
        str(nonbreaking_any.pk): "Any\u00a0rule",
        str(reserved_retired.pk): retired_label + " (1)",
        str(first_old.pk): retired_label + " (2)",
        str(second_old.pk): retired_label + " (3)",
        str(wide_old.pk): wide_old.name + dates(wide_old),
    }
    sign_in(page, "demo_technical", demo.password)
    page.goto(path("trend-list") + f"?show=any&rule={second_old.pk}")
    select = page.locator('select[name="rule"]')
    actual = select.evaluate(
        "(select) => Object.fromEntries(Array.from(select.options, opt => [opt.value, opt.label]))"
    )
    assert {key: actual[key] for key in expected} == expected
    assert len(set(actual.values())) == len(actual)
    expect(select).to_have_value(str(second_old.pk))
    assert expected[str(second_old.pk)] in page.locator(".vr-chips").inner_text()

    combo = page.get_by_role("combobox", name="Rule", exact=True)
    combo.click()
    menu = page.locator(f"[id='{combo.get_attribute('aria-controls')}']")
    wide_option = menu.locator(f"[data-value='{wide_old.pk}']")
    assert wide_option.locator(".vr-ts-text").inner_text() == expected[str(wide_old.pk)]
    wide_option.click()
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(select).to_have_value(str(wide_old.pk))
    assert expected[str(wide_old.pk)] in page.locator(".vr-chips").inner_text()
    combo.click()
    unfiltered = menu.locator('[data-value=""]')
    assert unfiltered.locator(".vr-ts-text").inner_text() == expected[""]
    unfiltered.click()
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(select).to_have_value("")
    assert page.get_by_role("link", name="Remove filter Rule:", exact=False).count() == 0


# ------------------------------------------------------------------------------ round 6


def article_for(page, surface, route):
    surface.locator("[data-vr-documentation-toggle]:visible").first.click()
    article = help_article(page)
    expect(article).to_have_attribute("data-vr-documentation-id", f"nonconformance-{route}")
    return article


def test_trend_action_matches_the_form_decision_hints_and_trend_help(page, sign_in_as):
    sign_in_as("supervisor")
    trend = waiting()
    action = "Start a CAPA"
    page.goto(path("trend-detail", trend.pk))
    link = page.get_by_role("link", name=action, exact=True).first
    expect(link).to_have_attribute("href", path("trend-capa", trend.pk))
    detail = article_for(page, page, "trend-detail")
    expect(detail.locator(".vr-help-steps").get_by_text(action, exact=True)).to_be_visible()
    expect(detail.get_by_text(action, exact=True).and_(detail.locator("dt"))).to_have_count(1)
    page.get_by_role("button", name="Close documentation", exact=True).click()

    page.goto(path("trend-capa", trend.pk))
    expect(page.get_by_role("heading", name=action, exact=True)).to_be_visible()
    expect(page.get_by_role("button", name=action, exact=True)).to_be_visible()
    form_help = article_for(page, form_of(page, action), "trend-capa")
    expect(form_help.get_by_role("heading", level=2)).to_have_text(action)
    for step in ("On the trend", "Choose the"):
        step_text = form_help.locator(".vr-help-steps li").filter(has_text=step)
        expect(step_text.get_by_text(action, exact=True)).to_be_visible()
    expect(form_help.get_by_text(action, exact=True).and_(form_help.locator("dt"))).to_have_count(1)
    page.get_by_role("button", name="Close documentation", exact=True).click()

    page.goto(path("trend-decision", trend.pk))
    hint = f"use {action} instead"
    expect(page.locator(".vr-form-note").filter(has_text=hint)).to_be_visible()
    expect(page.get_by_role("textbox", name="CAPA number")).to_have_accessible_description(
        f"For example CAPA-000012. To open a new one, {hint}."
    )
    decision = article_for(page, form_of(page, "Record decision"), "trend-decision")
    expect(decision.locator(".vr-help-steps").get_by_text(action, exact=True)).to_be_visible()
    expect(decision.locator("[data-vr-help-text]").filter(has_text=hint)).to_have_count(1)


def test_new_capa_help_names_the_action_on_the_trend_page(page, sign_in_as):
    sign_in_as("supervisor")
    trend = waiting()
    page.goto(path("trend-detail", trend.pk))
    link = page.locator(f'a[href="{path("trend-capa", trend.pk)}"]:visible').first
    expect(link).to_have_text("Start a CAPA")
    trend_action = link.inner_text()

    page.goto(path("capa-create"))
    expect(page.get_by_role("button", name="Open CAPA", exact=True)).to_be_visible()
    article = article_for(page, form_of(page, "Open CAPA"), "capa-create")
    article.locator("summary").filter(has_text="Fields and actions").click()
    field = article.get_by_text("Opened for", exact=True).and_(article.locator("dt"))
    reference = field.locator("xpath=following-sibling::dd")
    expect(reference).to_be_visible()
    assert trend_action in reference.inner_text(), (
        f"The Opened for help must name the trend action {trend_action!r}."
    )
