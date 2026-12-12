# ruff: noqa: F811
"""The audit summary page: access for every audience, the module switch, what it shows (tables,
table of contents, links) and what it never shows or writes. Synthetic data only. The clock stands
at 2027-06-15 12:00 in the laboratory's zone: the twelve months are July 2026 to June 2027."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse

from core.models import AuditEvent, LabModule
from internal_audits.tests.test_programme_services import (  # noqa: F401  (fixtures and helpers)
    add,
    approve,
    programme,
    write,
)
from internal_audits.tests.test_summary import (  # noqa: F401  (fixtures and helpers)
    TODAY,
    D,
    find,
    lab_zone,
    late,
    plan,
    quarterly,
    reported_audit,
    stamp,
    utc,
)
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db

STAFF = ["sup", "aud", "aud2", "tech", "agent", "manager", "admin"]
URL = reverse("internal_audits:summary")


@pytest.fixture(autouse=True)
def clock():
    with happened_at(utc(2027, 6, 15, 16)):
        yield


def text(response):
    return response.content.decode()


def main(response):
    page = text(response)
    return page[page.index("<main") : page.index("</main>")]


def card(page, heading_id):
    """The HTML of the card whose heading has the id `heading_id`."""
    start = page.index(f'id="{heading_id}"')
    end = page.find("</section>", start)
    return page[start : end if end != -1 else len(page)]


def numbers(html):
    return [int(n) for n in re.findall(r"<td[^>]*>(?:<strong>)?(\d+)", html)]


# ------------------------------------------------------------------------------ access


@pytest.mark.parametrize("who", STAFF)
def test_every_staff_role_reads(client, modules_on, who, request):
    client.force_login(request.getfixturevalue(who))
    response = client.get(URL)
    assert response.status_code == 200
    assert "Audit summary" in main(response) or "Audit summary" in text(response)


@pytest.mark.parametrize("who", ["portal", "no_role"])
def test_portal_and_no_role_are_refused(client, modules_on, who, request):
    client.force_login(request.getfixturevalue(who))
    assert client.get(URL).status_code == 403
    assert client.head(URL).status_code == 403


def test_anonymous_goes_to_sign_in_for_every_method(client, modules_on):
    for method in (client.get, client.head, client.post):
        response = method(URL)
        assert response.status_code == 302 and "/login" in response["Location"].lower()


def test_a_post_is_refused(client, modules_on, sup):
    client.force_login(sup)
    assert client.post(URL, {}).status_code == 405


def test_head_has_no_body(client, modules_on, sup):
    client.force_login(sup)
    response = client.head(URL)
    assert response.status_code == 200 and response.content == b""


@pytest.mark.parametrize("who", ["sup", "tech", "portal", "no_role"])
def test_module_off_is_404_for_signed_in_readers(client, modules_on, who, request):
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    client.force_login(request.getfixturevalue(who))
    assert client.get(URL).status_code == 404
    assert client.head(URL).status_code == 404


def test_module_off_is_404_before_sign_in_too(client, modules_on):
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    assert client.get(URL).status_code == 404


def test_module_off_is_404_for_a_post(client, modules_on, sup):
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    client.force_login(sup)
    assert client.post(URL, {}).status_code == 404


def test_the_response_is_never_stored(client, modules_on, sup):
    client.force_login(sup)
    assert "no-store" in client.get(URL)["Cache-Control"]


def test_the_page_writes_nothing(client, modules_on, quarterly, make_audit, sup):
    reported_audit(make_audit, [quarterly[0]])
    client.force_login(sup)
    before = AuditEvent.objects.count()
    for _ in range(2):
        assert client.get(URL).status_code == 200
    assert client.head(URL).status_code == 200
    assert AuditEvent.objects.count() == before


# ------------------------------------------------------------------------------ what is shown


def test_no_record_text_reaches_the_page(client, quarterly, make_audit, sup, aud):
    audit = reported_audit(
        make_audit,
        [quarterly[0]],
        title="ZEBRA-AUDIT-TITLE",
        areas="ZEBRA-AUDIT-AREAS",
        processes="ZEBRA-AUDIT-PROCESSES",
        requirements="ZEBRA-AUDIT-REQUIREMENTS",
        criteria="ZEBRA-AUDIT-CRITERIA",
        summary="ZEBRA-AUDIT-SUMMARY",
    )
    find(
        audit,
        sup,
        "Minor nonconformity",
        respond_by=TODAY - timedelta(days=3),
        statement="ZEBRA-STATEMENT",
        requirement="ZEBRA-REQUIREMENT",
        evidence="ZEBRA-EVIDENCE",
    )
    client.force_login(sup)
    response = client.get(URL)
    page = main(response)
    assert "Minor nonconformity" in page  # the class label is shown
    assert "ZEBRA" not in page
    assert "ZEBRA" not in text(response)


def test_an_empty_laboratory_shows_the_empty_states(client, modules_on, sup):
    client.force_login(sup)
    page = main(client.get(URL))
    for words in (
        "No programme in the last twelve months",
        "No audits started or reported in the last twelve months",
        "No findings in the reports of the last twelve months",
        "No responses past their date",
    ):
        assert words in page
    assert "Overdue findings" not in page


def test_a_programme_with_no_item_falling_due_shows_its_empty_state(client, programme, aud, sup):
    add(programme, aud, area="Waiting for approval")
    client.force_login(sup)
    page = main(client.get(URL))
    assert "No item falls due yet" in page
    assert "No programme in the last twelve months" not in page
    assert "1 item waiting for approval is not counted." in page


def test_programme_card_shows_items_parts_and_totals(client, programme, quarterly, make_audit, sup):
    first, _second = quarterly
    plan(make_audit, [first], D(2027, 8, 10))
    client.force_login(sup)
    page = main(client.get(URL))
    html = card(page, f"programme-{programme.pk}-heading")
    for label in ("Audited", "In progress", "Overdue", "Planned", "Due", "Not yet due"):
        assert f">{label}<" in html
    assert "1. <span" in html and "Receiving" in html and "Reporting" in html
    assert numbers(html) == [4, 0, 0, 1, 1, 1, 1] + [1, 0, 0, 0, 0, 1, 0] + [5, 0, 0, 1, 1, 2, 1]
    assert "Programme</th>" in html and "Removed items are not counted." in html


def test_programmes_are_listed_newest_period_first(client, modules_on, aud):
    older = write(aud, title="Older", period_from=D(2026, 3, 1), period_to=D(2026, 12, 31))
    newer = write(aud, title="Newer", period_from=D(2027, 1, 1), period_to=D(2027, 12, 31))
    client.force_login(aud)
    page = main(client.get(URL))
    assert page.index(newer.number) < page.index(older.number)


def test_audits_by_month_read_the_laboratory_month(client, modules_on, make_audit, sup):
    # 02:30 UTC on 1 April is 22:30 on 31 March in New York.
    stamp(plan(make_audit), started=utc(2027, 4, 1, 2, 30))
    client.force_login(sup)
    page = main(client.get(URL))
    html = card(page, "months-heading")
    march = re.search(r'<time datetime="2027-03">.*?</tr>', html, re.S).group(0)
    april = re.search(r'<time datetime="2027-04">.*?</tr>', html, re.S).group(0)
    assert numbers(march) == [1, 0, 0, 0] and numbers(april) == [0, 0, 0, 0]
    months = re.findall(r'<time datetime="(\d{4}-\d{2})"', html)
    assert months[0] == "2027-06" and months[-1] == "2026-07" and len(months) == 12
    assert "Twelve months" in html


def test_findings_by_class_and_area(client, quarterly, make_audit, sup):
    first, _second = quarterly
    audit = reported_audit(make_audit, [first])
    find(audit, sup, "Minor nonconformity", closed=True)
    find(audit, sup, " minor nonconformity")
    find(reported_audit(make_audit, []), sup, "Observation")
    client.force_login(sup)
    page = main(client.get(URL))
    by_class = card(page, "classes-heading")
    assert "Minor nonconformity" in by_class and "Observation" in by_class
    assert numbers(by_class) == [2, 1, 1, 1, 0, 1, 3, 1, 2]
    by_area = card(page, "areas-heading")
    assert "Receiving" in by_area and "Planned from no programme" not in by_area
    assert numbers(by_area) == [2, 1, 1]
    assert "1 finding of audits planned from no programme item (0 closed, 1 open) is not" in by_area


def test_responses_past_their_date_and_the_link(client, modules_on, make_audit, sup):
    client.force_login(sup)
    assert "Overdue findings" not in main(client.get(URL))
    late(make_audit, sup, 31, finding_class="Minor nonconformity")
    page = main(client.get(URL))
    html = card(page, "past-heading")
    assert numbers(html) == [0, 1, 0, 1, 0, 1, 0, 1]
    expected = reverse("internal_audits:finding-list") + "?show=overdue"
    assert f'href="{expected}"' in html and "Overdue findings" in html


# ------------------------------------------------------------------------------ navigation


def assert_contents(response, programmes):
    sidebar, page = text(response).split("<main", 1)
    toc = sidebar.split('aria-label="On this page"', 1)[1].split("</nav>", 1)[0]
    assert 'aria-controls="vr-context"' in page
    expected = [
        *programmes,
        ("laboratories-heading", "Audits by performing laboratory"),
        ("months-heading", "Audits by month"),
        ("classes-heading", "Findings by class"),
        ("areas-heading", "Findings by area"),
        ("past-heading", "Responses past their date"),
    ]
    assert re.findall(r'href="#([^"]+)">([^<]+)</a>', toc) == expected
    for anchor, label in expected:
        assert f'id="{anchor}">{label}</h2>' in page


def test_table_of_contents_has_one_entry_per_programme(client, modules_on, aud):
    one = write(aud, title="One", period_from=D(2027, 1, 1), period_to=D(2027, 12, 31))
    two = write(aud, title="Two", period_from=D(2026, 3, 1), period_to=D(2026, 12, 31))
    client.force_login(aud)
    response = client.get(URL)
    assert_contents(
        response,
        [(f"programme-{p.pk}-heading", f"Audits against {p.number}") for p in (one, two)],
    )
    assert "Audits against the programme" not in main(response)


def test_table_of_contents_without_a_programme(client, modules_on, sup):
    client.force_login(sup)
    response = client.get(URL)
    assert_contents(response, [("programmes-heading", "Audits against the programme")])
    assert "Audits against PRG-" not in main(response)


def test_the_audit_list_links_to_the_summary_not_the_classes(client, modules_on, sup):
    client.force_login(sup)
    page = text(client.get(reverse("internal_audits:list")))
    assert f'href="{URL}"' in page and ">Audit summary</a>" in page
    assert f'href="{reverse("internal_audits:classes")}"' not in page
    assert ">Finding classes</a>" not in page


def test_the_findings_list_links_to_the_classes(client, modules_on, sup):
    client.force_login(sup)
    page = text(client.get(reverse("internal_audits:finding-list")))
    assert f'href="{reverse("internal_audits:classes")}"' in page
    assert ">Finding classes</a>" in page
