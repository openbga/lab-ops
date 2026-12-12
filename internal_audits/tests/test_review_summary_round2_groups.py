"""Spelling, totals and empty states through the ordinary summary view."""

import re
from datetime import date, timedelta
from html import unescape

import pytest
from django.urls import reverse

from internal_audits import services
from internal_audits.tests.conftest import go
from internal_audits.tests.test_pages import record
from internal_audits.tests.test_programme_services import add, approve, write
from internal_audits.tests.test_review_summary_round1_counts import (
    BEFORE_MIDNIGHT,
    at_noon,
    configure_classes,
)
from internal_audits.tests.test_services import sign, start_audit
from internal_audits.tests.test_summary_pages import card, main
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db
OPENED = date(2027, 1, 15)
DUE = OPENED + timedelta(days=1)
URL = reverse("internal_audits:summary")


def summary_page(client, tech):
    with happened_at(BEFORE_MIDNIGHT):
        client.force_login(tech)
        response = client.get(URL)
    assert response.status_code == 200
    return response


def plain_text(fragment):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", fragment)).split())


def panel_text(response, heading):
    # card() starts at the heading's id attribute.
    return plain_text("<h2 " + card(main(response), heading))


def help_for(response, section_title, label):
    sections = response.context["page_documentation"]["sections"]
    section = next(section for section in sections if section["title"] == section_title)
    return next(item["description"] for item in section["items"] if item["label"] == label)


@pytest.mark.parametrize("reverse_order", [False, True], ids=["forward", "reverse"])
def test_unicode_keys_and_least_display_spellings_across_audits(
    client, make_audit, sup, tech, reverse_order
):
    names = ["Ｏﬃｃｅ　Ｃａｆé", "Office\t  Cafe\u0301", "Office\u00a0\u00a0Café", "OfficeCafé"]
    with happened_at(at_noon(OPENED)):
        programme = write(sup)
        items = [add(programme, sup, area=name) for name in names]
        approve(programme, sup)
        for index in reversed(range(4)) if reverse_order else range(4):
            # The class editor collapses whitespace before saving. Area spellings go through
            # the programme service. All three summary tables must compare their stored values.
            choice = configure_classes(sup, names[index]).other_classes[0]
            linked = [items[index]]
            if index == 0:
                linked.append(items[2])  # Same normalized area twice on the same audit.
            audit = start_audit(make_audit(items=linked), sup)
            record(audit, sup, finding_class=choice, respond_by=None if index == 1 else DUE)
            sign(audit, sup)

    response = summary_page(client, tech)
    counts = response.context["counts"]
    for table in ["classes", "areas"]:
        assert [(r["key"], r["label"], r["findings"]) for r in counts[table]] == [
            ("office café", "Office Cafe\u0301", 3),
            ("officecafé", "OfficeCafé", 1),
        ]
        assert "Office Cafe\u0301" in panel_text(response, f"{table}-heading")
    assert [(r["key"], r["label"], r["total"]) for r in counts["past"]] == [
        ("office café", "Office Café", 2),
        ("officecafé", "OfficeCafé", 1),
    ]
    assert counts["finding_totals"] == {"findings": 4, "closed": 0, "open": 4}
    assert counts["unplanned"] == {"findings": 0, "closed": 0, "open": 0}


def make_report(make_audit, sup, items, opened, closed):
    audit = start_audit(make_audit(items=items), sup)
    for _ in range(opened):
        record(audit, sup)
    to_close = [record(audit, sup) for _ in range(closed)]
    sign(audit, sup)
    for finding in to_close:
        go(
            services.close_finding,
            sup,
            audit,
            finding=finding,
            note="Reviewed.",
            reason="The correction has been checked.",
        )


@pytest.mark.parametrize("has_area", [False, True], ids=["no-area", "named-area"])
@pytest.mark.parametrize(
    ("opened", "closed"),
    [(0, 0), (1, 0), (0, 1), (2, 0), (0, 2), (1, 2)],
    ids=["zero", "one-open", "one-closed", "all-open", "all-closed", "mixed"],
)
def test_area_rows_note_and_empty_state(client, make_audit, sup, tech, has_area, opened, closed):
    with happened_at(at_noon(OPENED)):
        configure_classes(sup, "Observation")
        if has_area:
            programme = write(sup)
            item = add(programme, sup, area="Planned from no programme")
            approve(programme, sup)
            make_report(make_audit, sup, [item], 1, 1)
        # A real signed report without findings must give the same empty state as no reports.
        make_report(make_audit, sup, [], opened, closed)

    response = summary_page(client, tech)
    counts = response.context["counts"]
    total = opened + closed
    assert counts["unplanned"] == {"findings": total, "closed": closed, "open": opened}
    assert counts["finding_totals"]["findings"] == total + (2 if has_area else 0)
    assert [(r["label"], r["closed"], r["open"]) for r in counts["areas"]] == (
        [("Planned from no programme", 1, 1)] if has_area else []
    )
    section = panel_text(response, "areas-heading")
    assert ('aria-labelledby="areas-heading"' in card(main(response), "areas-heading")) == has_area
    assert ("No findings of audits planned from a programme" in section) == (
        total > 0 and not has_area
    )
    assert ("No findings in the reports of the last twelve months" in section) == (
        not total and not has_area
    )
    if total:
        noun, verb = ("finding", "is") if total == 1 else ("findings", "are")
        assert (
            f"{total} {noun} of audits planned from no programme item "
            f"({closed} closed, {opened} open) {verb} not counted here."
        ) in section


def test_area_help_matches_a_populated_table_with_no_unplanned_findings(
    client, make_audit, sup, tech
):
    with happened_at(at_noon(OPENED)):
        configure_classes(sup, "Observation")
        programme = write(sup)
        item = add(programme, sup)
        approve(programme, sup)
        make_report(make_audit, sup, [item], 1, 1)
    response = summary_page(client, tech)
    help_text = help_for(
        response, "Findings by area", "Findings of audits planned from no programme item"
    )
    area_panel = card(main(response), "areas-heading")
    footer = plain_text(area_panel.partition('<div class="card-footer">')[2])
    assert response.context["counts"]["unplanned"] == {"findings": 0, "closed": 0, "open": 0}
    if "the note under the table says how many" in help_text and not re.search(
        r"only when|when (?:any|some|there are)|if (?:any|there are)", help_text, re.I
    ):
        assert "0 findings of audits planned from no programme item" in footer, footer


def test_class_help_explains_which_spacing_differences_merge(client, make_audit, sup, tech):
    with happened_at(at_noon(OPENED)):
        configure_classes(sup, "Recheck\nRe check")
        audit = start_audit(make_audit(), sup)
        for name in ("Recheck", "Re check"):
            record(audit, sup, finding_class=name)
        sign(audit, sup)
    response = summary_page(client, tech)
    rows = [r["label"] for r in response.context["counts"]["classes"]]
    assert sorted(rows) == ["Re check", "Recheck"]
    description = help_for(response, "Findings by class", "Class")
    # The two spellings differ only by a space. The summary intentionally keeps word
    # boundaries, so its help must qualify a claim that differences in spaces merge.
    if "when they differ only in letter case, in spaces" in description:
        assert re.search(r"collaps|runs of|consecutive|repeated|surrounding", description, re.I), (
            f"Separate class rows {rows!r}; help says: {description}"
        )
