"""The master list: the document list's Approved by and Last review columns, its sort by last
review, and the CSV export of what the list's current view lists (documents:master-list): each
column for documents in every state, its approver as signed, the filters, the guard against
formulas, the limit and who reaches it. Synthetic data only."""

import csv
import io
from datetime import UTC, datetime, time, timedelta
from html import unescape
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import LabModule
from documents import services
from documents.models import Document, ReviewOutcome
from documents.views import MASTER_HEADER
from teams.models import Team

from .conftest import grant
from .test_reviews import (
    approve,
    at,
    fresh,
    review,
    set_period,
    submit,
    upload,
)

NO_CHANGE = ReviewOutcome.NO_CHANGE
REVISION = ReviewOutcome.REVISION_NEEDED
LIST = "documents:list"
EXPORT = "documents:master-list"


def export_url(**params):
    url = reverse(EXPORT)
    return f"{url}?{'&'.join(f'{k}={v}' for k, v in params.items())}" if params else url


def rename(user, first, last):
    User.objects.filter(pk=user.pk).update(first_name=first, last_name=last)
    return User.objects.get(pk=user.pk)


def rows_of(response):
    text = response.content.decode("utf-8-sig")
    table = list(csv.reader(io.StringIO(text)))
    return [dict(zip(table[0], row, strict=True)) for row in table[1:]]


def numbers_of(response):
    return [row["Number"] for row in rows_of(response)]


def listed(client, **params):
    """The numbers the list page lists for `params`, in its order, from one page of 100."""
    answer = client.get(reverse(LIST), {"per_page": 100, **params})
    assert answer.status_code == 200
    return [d.number for d in answer.context["page_obj"]]


def iso(day):
    return day.isoformat() if day else ""


def make_document(lead, team, number, title="Glucose assay", doc_type="procedure"):
    return services.create_document(
        actor=lead, number=number, title=title, doc_type=doc_type, owner_team=team
    )


@pytest.fixture
def today(module_on):
    return services.laboratory_today()


@pytest.fixture
def hematology(db):
    return Team.objects.create(slug="hematology", name="Hematology")


@pytest.fixture
def approver_one(director):
    return rename(director, "Dana", "Director")


@pytest.fixture
def approver_two(make_user):
    return rename(
        grant(make_user("approver2", "technical"), "approve_procedures"), "Sam", "Approver"
    )


@pytest.fixture
def signed_in_lead(client, lead):
    client.force_login(lead)
    return client


@pytest.fixture
def world(module_on, today, lead, team, hematology, approver_one, approver_two, pdf):
    """Documents in every state, by number:
    A effective, signed by Dana Director, reviewed twice (the latest found a revision needed);
    B effective, signed by Sam Approver on another day, reviewed once (no change needed);
    C a policy with a version in review only; G a procedure with a version in review only;
    D effective and retiring in 30 days; E retired 10 days ago; F effective, no review period."""
    docs = {}

    def effective(document, approver, signed_day, from_day, label="1"):
        with at(signed_day):
            version = upload(lead, document, pdf, label)
            submit(lead, document, version)
            approve(approver, document, version)
            services.schedule_version(
                actor=lead,
                document=fresh(document),
                version_id=version.pk,
                effective_from=from_day,
                expected_revision=fresh(document).revision,
                reason="Release the approved document for use.",
            )
        return fresh(version)

    a = make_document(lead, team, "SOP-A-001", "Glucose assay")
    effective(a, approver_one, today - timedelta(days=40), today - timedelta(days=40))
    set_period(lead, a, 12)
    with at(today - timedelta(days=30)):
        review(approver_one, a, fresh(a).versions.get(), NO_CHANGE)
    with at(today - timedelta(days=5)):
        review(approver_one, a, fresh(a).versions.get(), REVISION, note="Step 3 is out of date.")
    docs["A"] = a

    b = make_document(lead, hematology, "SOP-B-002", "Blood count")
    effective(b, approver_two, today - timedelta(days=21), today - timedelta(days=20), label="2.1")
    set_period(lead, b, 6)
    with at(today - timedelta(days=3)):
        review(approver_two, b, fresh(b).versions.get(), NO_CHANGE)
    docs["B"] = b

    c = make_document(lead, team, "POL-C-003", "Records policy", doc_type="policy")
    version = upload(lead, c, pdf)
    submit(lead, c, version)
    docs["C"] = c

    d = make_document(lead, team, "SOP-D-004", "Urine culture")
    effective(d, approver_one, today - timedelta(days=15), today - timedelta(days=15))
    set_period(lead, d, 12)
    services.retire_document(
        actor=lead,
        document=fresh(d),
        retired_on=today + timedelta(days=30),
        reason="Replaced by a new method.",
        expected_revision=fresh(d).revision,
    )
    docs["D"] = d

    e = make_document(lead, hematology, "SOP-E-005", "Old stain")
    effective(e, approver_two, today - timedelta(days=60), today - timedelta(days=60))
    with at(today - timedelta(days=10)):
        services.retire_document(
            actor=lead,
            document=fresh(e),
            retired_on=today - timedelta(days=10),
            reason="No longer performed.",
            expected_revision=fresh(e).revision,
        )
    docs["E"] = e

    f = make_document(lead, team, "SOP-F-006", "Specimen labelling")
    effective(f, approver_two, today - timedelta(days=5), today - timedelta(days=5))
    docs["F"] = f

    g = make_document(lead, team, "SOP-G-007", "Reagent storage")
    version = upload(lead, g, pdf)
    submit(lead, g, version)
    docs["G"] = g
    return docs


# ------------------------------------------------------------------------------ the file


@pytest.mark.django_db
def test_the_file_is_a_utf8_csv_attachment_with_the_header_that_is_never_cached(
    signed_in_lead, world
):
    answer = signed_in_lead.get(export_url(show="every"))
    assert answer.status_code == 200
    assert answer["Content-Type"] == "text/csv; charset=utf-8"
    assert answer.content.startswith(b"\xef\xbb\xbf")
    assert answer.content[3:].startswith(b"Number,Title,Type,Owner team,Status")
    disposition = answer["Content-Disposition"]
    assert disposition.startswith('attachment; filename="documents-master-list-')
    stamp = disposition.split("documents-master-list-")[1].removesuffix('.csv"')
    datetime.strptime(stamp, "%Y%m%d-%H%M%S")  # noqa: DTZ007 - only the format is checked
    cache = answer["Cache-Control"]
    assert "no-store" in cache or "no-cache" in cache
    assert "max-age=0" in cache or "no-store" in cache
    header = next(csv.reader(io.StringIO(answer.content.decode("utf-8-sig"))))
    assert header == [
        "Number",
        "Title",
        "Type",
        "Owner team",
        "Status",
        "Version in effect",
        "Effective from",
        "Approved by",
        "Approved on",
        "Review period (months)",
        "Last review",
        "Last review outcome",
        "Next review",
        "Review status",
        "Retired from",
        "Approval meaning",
        "Approved at",
        "Reviewed by",
        "Review meaning",
        "Reviewed at",
        "Performing laboratory",
    ]
    assert tuple(header) == MASTER_HEADER


@pytest.mark.django_db
def test_every_column_for_documents_in_every_state(signed_in_lead, world, today):
    rows = {row["Number"]: row for row in rows_of(signed_in_lead.get(export_url(show="every")))}
    assert sorted(rows) == sorted(d.number for d in world.values())
    for row in rows.values():
        assert row.pop("Performing laboratory") == "Whole organization"
        approved = row.pop("Approved at")
        reviewed = row.pop("Reviewed at")
        assert row.pop("Approval meaning") == ("Approved" if row["Approved on"] else "")
        assert row.pop("Review meaning") == ("Reviewed" if row["Last review"] else "")
        assert bool(row.pop("Reviewed by")) == bool(row["Last review"])
        for stamp, day_column in [(approved, "Approved on"), (reviewed, "Last review")]:
            assert bool(stamp) == bool(row[day_column])
            if stamp:
                signed_at = datetime.fromisoformat(stamp)
                assert signed_at.utcoffset() is not None
                assert signed_at.date().isoformat() == row[day_column]
    day = timedelta

    assert rows["SOP-A-001"] == {
        "Number": "SOP-A-001",
        "Title": "Glucose assay",
        "Type": "Procedure",
        "Owner team": "Chemistry",
        "Status": "Effective",
        "Version in effect": "1",
        "Effective from": iso(today - day(days=40)),
        "Approved by": "Dana Director",
        "Approved on": iso(today - day(days=40)),
        "Review period (months)": "12",
        "Last review": iso(today - day(days=5)),
        "Last review outcome": "Revision needed",
        "Next review": iso(services.add_months(today - day(days=30), 12)),
        "Review status": "Revision needed",
        "Retired from": "",
    }
    assert rows["SOP-B-002"] == {
        "Number": "SOP-B-002",
        "Title": "Blood count",
        "Type": "Procedure",
        "Owner team": "Hematology",
        "Status": "Effective",
        "Version in effect": "2.1",
        "Effective from": iso(today - day(days=20)),
        "Approved by": "Sam Approver",
        "Approved on": iso(today - day(days=21)),
        "Review period (months)": "6",
        "Last review": iso(today - day(days=3)),
        "Last review outcome": "No change needed",
        "Next review": iso(services.add_months(today - day(days=3), 6)),
        "Review status": "Not yet due",
        "Retired from": "",
    }
    blank = {
        "Version in effect": "",
        "Effective from": "",
        "Approved by": "",
        "Approved on": "",
        "Review period (months)": "",
        "Last review": "",
        "Last review outcome": "",
        "Next review": "",
        "Review status": "",
        "Retired from": "",
    }
    assert rows["POL-C-003"] == {
        **blank,
        "Number": "POL-C-003",
        "Title": "Records policy",
        "Type": "Policy",
        "Owner team": "Chemistry",
        "Status": "No version in effect",
    }
    assert rows["SOP-G-007"]["Status"] == "No version in effect"
    assert rows["SOP-G-007"]["Approved by"] == rows["SOP-G-007"]["Approved on"] == ""
    # Retiring in the future: still in effect, with the day it retires and no next review.
    assert rows["SOP-D-004"] == {
        "Number": "SOP-D-004",
        "Title": "Urine culture",
        "Type": "Procedure",
        "Owner team": "Chemistry",
        "Status": "Effective",
        "Version in effect": "1",
        "Effective from": iso(today - day(days=15)),
        "Approved by": "Dana Director",
        "Approved on": iso(today - day(days=15)),
        "Review period (months)": "12",
        "Last review": "",
        "Last review outcome": "",
        "Next review": "",
        "Review status": "",
        "Retired from": iso(today + day(days=30)),
    }
    # Retired: no version in effect, so nothing of its approval or review is shown.
    assert rows["SOP-E-005"] == {
        **blank,
        "Number": "SOP-E-005",
        "Title": "Old stain",
        "Type": "Procedure",
        "Owner team": "Hematology",
        "Status": "Retired",
        "Retired from": iso(today - day(days=10)),
    }
    # No review period: no next review and no review status.
    assert rows["SOP-F-006"] == {
        **blank,
        "Number": "SOP-F-006",
        "Title": "Specimen labelling",
        "Type": "Procedure",
        "Owner team": "Chemistry",
        "Status": "Effective",
        "Version in effect": "1",
        "Effective from": iso(today - day(days=5)),
        "Approved by": "Sam Approver",
        "Approved on": iso(today - day(days=5)),
    }


@pytest.mark.django_db
def test_each_row_shows_its_own_approver_and_approval_day(signed_in_lead, world, today):
    """An earlier draft showed one approver on every row."""
    rows = {row["Number"]: row for row in rows_of(signed_in_lead.get(export_url()))}
    approvals = {
        number: (row["Approved by"], row["Approved on"])
        for number, row in rows.items()
        if row["Approved by"]
    }
    assert approvals == {
        "SOP-A-001": ("Dana Director", iso(today - timedelta(days=40))),
        "SOP-B-002": ("Sam Approver", iso(today - timedelta(days=21))),
        "SOP-D-004": ("Dana Director", iso(today - timedelta(days=15))),
        "SOP-F-006": ("Sam Approver", iso(today - timedelta(days=5))),
    }


@pytest.mark.django_db
def test_the_approver_is_the_name_as_signed_after_the_account_is_renamed(
    signed_in_lead, world, approver_one
):
    rename(approver_one, "Dana", "Renamed-Later")
    rows = {row["Number"]: row for row in rows_of(signed_in_lead.get(export_url()))}
    assert rows["SOP-A-001"]["Approved by"] == "Dana Director"
    assert rows["SOP-D-004"]["Approved by"] == "Dana Director"
    page = signed_in_lead.get(reverse(LIST))
    assert "Dana Director" in page.content.decode()
    assert "Renamed-Later" not in page.content.decode()


@pytest.mark.django_db
def test_approved_on_is_the_laboratorys_day_of_the_signing(
    signed_in_lead, module_on, lead, team, approver_one, pdf, today
):
    """Signed at 23:30 on the laboratory's day, which is the next day in UTC."""
    yesterday = today - timedelta(days=1)
    moment = timezone.make_aware(datetime.combine(yesterday, time(23, 30)))
    assert moment.astimezone(UTC).date() != yesterday  # the zone is behind UTC
    document = make_document(lead, team, "SOP-NIGHT-001")
    with at(moment):
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        approve(approver_one, document, version)
        services.schedule_version(
            actor=lead,
            document=fresh(document),
            version_id=version.pk,
            effective_from=yesterday,
            expected_revision=fresh(document).revision,
            reason="Release the approved document for use.",
        )
    row = rows_of(signed_in_lead.get(export_url()))[0]
    assert row["Approved on"] == iso(yesterday)
    assert row["Effective from"] == iso(yesterday)


# ------------------------------------------------------------------------------ the filters


SHOWS = ["", "review", "due", "retired", "every"]


@pytest.mark.django_db
@pytest.mark.parametrize("show", SHOWS)
def test_each_view_exports_the_documents_the_list_lists(signed_in_lead, world, show):
    expected = listed(signed_in_lead, show=show)
    exported = numbers_of(signed_in_lead.get(export_url(show=show)))
    assert exported == expected
    assert exported == sorted(exported)
    assert exported  # every view of this data lists something


@pytest.mark.django_db
def test_the_views_hold_what_they_say(signed_in_lead, world):
    def of(show):
        return set(numbers_of(signed_in_lead.get(export_url(show=show))))

    assert of("") == {"SOP-A-001", "SOP-B-002", "POL-C-003", "SOP-D-004", "SOP-F-006", "SOP-G-007"}
    assert of("every") == {d.number for d in world.values()}
    assert of("retired") == {"SOP-E-005"}
    assert of("review") == {"POL-C-003", "SOP-G-007"}
    assert of("due") == {"SOP-A-001"}  # the latest review found a revision needed


@pytest.mark.django_db
@pytest.mark.parametrize(
    "params",
    [
        {"q": "SOP-B"},
        {"q": "glucose"},
        {"q": "GLUCOSE", "show": "every"},
        {"q": "nothing-matches-this"},
        {"doc_type": "policy"},
        {"doc_type": "procedure", "show": "every"},
        {"owner_team": "hematology", "show": "every"},
        {"owner_team": "chemistry"},
        {"q": "SOP", "doc_type": "procedure", "owner_team": "chemistry", "show": "every"},
    ],
)
def test_search_and_filters_narrow_the_export_as_they_narrow_the_list(
    signed_in_lead, world, team, hematology, params
):
    params = dict(params)
    if "owner_team" in params:
        params["owner_team"] = {"chemistry": team, "hematology": hematology}[
            params["owner_team"]
        ].pk
    expected = listed(signed_in_lead, **params)
    exported = numbers_of(signed_in_lead.get(export_url(**params)))
    assert exported == expected
    # The filter does narrow what the unfiltered export holds.
    everything = numbers_of(signed_in_lead.get(export_url(show=params.get("show", ""))))
    assert set(exported) <= set(everything)
    if params.get("q") != "GLUCOSE":
        assert exported != everything or params == {"q": "SOP"}


@pytest.mark.django_db
def test_known_filter_results(signed_in_lead, world, team, hematology):
    def of(**params):
        return numbers_of(signed_in_lead.get(export_url(**params)))

    assert of(q="SOP-B") == ["SOP-B-002"]
    assert of(q="glucose") == ["SOP-A-001"]
    assert of(q="  glucose  ") == ["SOP-A-001"]
    assert of(q="nothing-matches-this") == []
    assert of(doc_type="policy") == ["POL-C-003"]
    assert of(owner_team=hematology.pk) == ["SOP-B-002"]  # E is retired
    assert of(owner_team=hematology.pk, show="every") == ["SOP-B-002", "SOP-E-005"]
    assert of(owner_team=team.pk, doc_type="procedure", q="culture") == ["SOP-D-004"]


@pytest.mark.django_db
def test_an_export_with_no_documents_is_the_header_only(signed_in_lead, world):
    answer = signed_in_lead.get(export_url(q="nothing-matches-this"))
    assert answer.status_code == 200
    assert answer.content.decode("utf-8-sig").splitlines() == [",".join(MASTER_HEADER)]


@pytest.mark.django_db
def test_the_export_is_every_row_not_a_page(signed_in_lead, module_on, lead, team):
    for n in range(60):
        make_document(lead, team, f"SOP-BULK-{n:03d}", f"Bulk {n}")
    assert len(listed(signed_in_lead)) == 60
    page = signed_in_lead.get(reverse(LIST), {"per_page": 25, "page": 2})
    assert len(page.context["page_obj"]) == 25
    assert numbers_of(signed_in_lead.get(export_url())) == [f"SOP-BULK-{n:03d}" for n in range(60)]
    # Its page and sort are not the export's: it is by number whatever the list was sorted by.
    answer = signed_in_lead.get(export_url(sort="-title", page=2, per_page=25))
    assert numbers_of(answer) == [f"SOP-BULK-{n:03d}" for n in range(60)]


@pytest.mark.django_db
def test_the_export_is_ordered_by_number(signed_in_lead, module_on, lead, team):
    for number in ("SOP-Z-1", "SOP-B-1", "POL-Y-1", "SOP-A-1"):
        make_document(lead, team, number)
    assert numbers_of(signed_in_lead.get(export_url())) == [
        "POL-Y-1",
        "SOP-A-1",
        "SOP-B-1",
        "SOP-Z-1",
    ]


@pytest.mark.django_db
def test_the_in_review_view_for_a_non_approver_lists_nothing(client, world, tech, agent):
    for account in (tech, agent):
        client.force_login(account)
        assert listed(client, show="review") == []
        assert numbers_of(client.get(export_url(show="review"))) == []


@pytest.mark.django_db
def test_the_in_review_view_for_an_approver_lists_only_their_types(
    client, world, director, policy_approver
):
    client.force_login(director)
    assert numbers_of(client.get(export_url(show="review"))) == ["SOP-G-007"]
    assert listed(client, show="review") == ["SOP-G-007"]
    client.force_login(policy_approver)
    assert numbers_of(client.get(export_url(show="review"))) == ["POL-C-003"]
    assert listed(client, show="review") == ["POL-C-003"]


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["lead", "admin", "tech", "agent", "director", "policy_approver"])
def test_every_staff_role_exports_the_same_current_view(request, client, world, who):
    client.force_login(request.getfixturevalue(who))
    answer = client.get(export_url())
    assert answer.status_code == 200
    assert numbers_of(answer) == listed(client)
    assert len(numbers_of(answer)) == 6


# ------------------------------------------------------------------------------ formulas


@pytest.mark.django_db
def test_text_a_spreadsheet_would_read_as_a_formula_gets_an_apostrophe(
    signed_in_lead, module_on, lead, team, approver_one, pdf
):
    formula_team = Team.objects.create(slug="formula", name="=SUM(A1)")
    document = make_document(lead, formula_team, "SOP-FORM-001", "+cmd")
    make_document(lead, team, "SOP-FORM-002", "  @spaced")
    make_document(lead, team, "SOP-FORM-003", "-dash")
    make_document(lead, team, "SOP-FORM-004", "Plain title")
    rename(approver_one, "=HYPERLINK", "Danger")
    with at(timezone.localdate()):
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        approve(approver_one, document, version)
        services.schedule_version(
            actor=lead,
            document=fresh(document),
            version_id=version.pk,
            effective_from=timezone.localdate(),
            expected_revision=fresh(document).revision,
            reason="Release the approved document for use.",
        )
    rows = {row["Number"]: row for row in rows_of(signed_in_lead.get(export_url()))}
    assert rows["SOP-FORM-001"]["Title"] == "'+cmd"
    assert rows["SOP-FORM-001"]["Owner team"] == "'=SUM(A1)"
    assert rows["SOP-FORM-001"]["Approved by"] == "'=HYPERLINK Danger"
    assert rows["SOP-FORM-002"]["Title"] == "'@spaced"
    assert rows["SOP-FORM-003"]["Title"] == "'-dash"
    assert rows["SOP-FORM-004"]["Title"] == "Plain title"
    assert rows["SOP-FORM-004"]["Owner team"] == "Chemistry"
    # The day cells (ISO dates) and the versions carry no apostrophe.
    assert rows["SOP-FORM-001"]["Effective from"] == iso(timezone.localdate())
    assert rows["SOP-FORM-001"]["Version in effect"] == "1"


# ------------------------------------------------------------------------------ limit, refusal


@pytest.mark.django_db
def test_more_than_the_limit_returns_to_the_list_with_the_filters_and_a_message(
    signed_in_lead, world, monkeypatch
):
    monkeypatch.setattr("documents.views.EXPORT_LIMIT", 1)
    answer = signed_in_lead.get(export_url(show="every", q="SOP"))
    assert answer.status_code == 302
    target = urlsplit(answer["Location"])
    assert target.path == reverse(LIST)
    assert parse_qs(target.query) == {"show": ["every"], "q": ["SOP"]}
    followed = signed_in_lead.get(answer["Location"])
    shown = [str(m) for m in followed.context["messages"]]
    assert len(shown) == 1 and "at most 1 documents" in shown[0]
    # Exactly the limit is exported.
    ok = signed_in_lead.get(export_url(q="Glucose"))
    assert ok.status_code == 200 and numbers_of(ok) == ["SOP-A-001"]


@pytest.mark.django_db
def test_a_filter_the_list_refuses_returns_to_the_list_with_the_same_filters(signed_in_lead, world):
    answer = signed_in_lead.get(export_url(show="bogus", q="x"))
    assert answer.status_code == 302
    target = urlsplit(answer["Location"])
    assert target.path == reverse(LIST)
    assert parse_qs(target.query) == {"show": ["bogus"], "q": ["x"]}
    for params in ({"doc_type": "nonsense"}, {"owner_team": "99999999"}, {"owner_team": "abc"}):
        answer = signed_in_lead.get(export_url(**params))
        assert answer.status_code == 302 and answer["Location"].startswith(reverse(LIST))
        assert not answer["Location"].endswith(reverse(LIST))
    # The list says what it was given: a refused filter lists no rows.
    assert listed(signed_in_lead, show="bogus") == []


# ------------------------------------------------------------------------------ audiences


@pytest.mark.django_db
def test_the_module_off_makes_the_export_not_found(signed_in_lead, world):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert signed_in_lead.get(export_url()).status_code == 404
    assert signed_in_lead.get(export_url(show="every")).status_code == 404


@pytest.mark.django_db
def test_an_anonymous_visitor_is_sent_to_sign_in(client, world):
    answer = client.get(export_url())
    assert answer.status_code == 302
    assert answer["Location"].startswith(reverse(settings.LOGIN_URL))


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["portal", "no_role"])
def test_a_portal_account_and_a_staff_account_without_a_role_are_refused(
    request, client, world, who
):
    client.force_login(request.getfixturevalue(who))
    assert client.get(export_url()).status_code == 403
    assert client.get(export_url(show="every")).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_only_get_is_answered(signed_in_lead, world, method):
    assert getattr(signed_in_lead, method)(export_url()).status_code == 405


# ------------------------------------------------------------------------------ the list page


def main_of(response):
    html = unescape(response.content.decode())
    start = html.find("<main")
    return html[start : html.find("</main>", start)] if start != -1 else html


@pytest.mark.django_db
def test_every_staff_role_is_offered_the_export_and_it_carries_the_filters_only(
    request, client, world
):
    params = {
        "q": "glucose",
        "show": "every",
        "doc_type": "procedure",
        "page": "1",
        "per_page": "50",
        "sort": "-title",
    }
    for who in ("lead", "admin", "tech", "agent", "director", "policy_approver"):
        client.force_login(request.getfixturevalue(who))
        page = client.get(reverse(LIST), params)
        link = page.context["export_url"]
        target = urlsplit(link)
        assert target.path == reverse(EXPORT)
        assert parse_qs(target.query) == {
            "q": ["glucose"],
            "show": ["every"],
            "doc_type": ["procedure"],
        }
        html = page.content.decode()
        assert "Export master list" in html
        assert link.replace("&", "&amp;") in html or link in html
        plain = client.get(reverse(LIST))
        assert plain.context["export_url"] == reverse(EXPORT)
        assert f'href="{reverse(EXPORT)}"' in plain.content.decode()


@pytest.mark.django_db
def test_the_export_link_omits_empty_filters(signed_in_lead, world):
    page = signed_in_lead.get(reverse(LIST), {"q": "", "show": "", "doc_type": "policy"})
    assert parse_qs(urlsplit(page.context["export_url"]).query) == {"doc_type": ["policy"]}


@pytest.mark.django_db
def test_the_list_renders_the_approver_and_the_last_review(signed_in_lead, world, today):
    page = signed_in_lead.get(reverse(LIST), {"show": "every"})
    html = page.content.decode()
    assert 'data-vr-grid-version="2"' in html
    assert 'data-vr-col="approved_by"' in html and "Approved by" in html
    assert 'data-vr-col="last_review"' in html and "Last review" in html
    main = main_of(page)
    assert "Dana Director" in main and "Sam Approver" in main
    assert f'datetime="{iso(today - timedelta(days=40))}"' in main  # A's approval and last clear
    assert iso(today - timedelta(days=21)) in main  # B's approval day
    assert f'datetime="{iso(today - timedelta(days=5))}"' in main  # A's last review
    assert f'datetime="{iso(today - timedelta(days=3))}"' in main  # B's last review
    assert "Revision needed" in main and "No change needed" in main
    # The two columns are hidden until the person shows them.
    for column in ("approved_by", "last_review"):
        header = html[
            html.index(f'data-vr-col="{column}"') - 200 : html.index(f'data-vr-col="{column}"')
            + 200
        ]
        assert "data-vr-col-hidden" in header


@pytest.mark.django_db
def test_the_list_row_shows_the_approver_beside_its_own_document(signed_in_lead, world):
    page = signed_in_lead.get(reverse(LIST), {"show": "every"})
    rows = {d.number: d for d in page.context["page_obj"]}
    assert rows["SOP-A-001"].current_approver == "Dana Director"
    assert rows["SOP-B-002"].current_approver == "Sam Approver"
    assert rows["SOP-F-006"].current_approver == "Sam Approver"
    assert rows["SOP-E-005"].current_approver is None
    assert rows["POL-C-003"].current_approver is None


@pytest.mark.django_db
def test_the_list_sorts_by_last_review_with_the_undated_last_when_newest_first(
    signed_in_lead, world
):
    dated = ["SOP-B-002", "SOP-A-001"]  # B reviewed 3 days ago, A 5 days ago
    undated = ["POL-C-003", "SOP-D-004", "SOP-E-005", "SOP-F-006", "SOP-G-007"]
    newest = listed(signed_in_lead, show="every", sort="-last_review")
    assert newest == dated + undated
    oldest = listed(signed_in_lead, show="every", sort="last_review")
    assert oldest == undated + dated[::-1]
    answer = signed_in_lead.get(reverse(LIST), {"show": "every", "sort": "-last_review"})
    assert answer.status_code == 200 and answer.context["sort"] == "-last_review"
    # Sorting does not change the export link.
    assert parse_qs(urlsplit(answer.context["export_url"]).query) == {"show": ["every"]}


@pytest.mark.django_db
def test_an_unreviewed_document_with_a_review_of_an_earlier_version_shows_none(
    signed_in_lead, world, lead, approver_one, pdf, today
):
    """The last review is of the version in effect: a new version in effect starts afresh."""
    document = world["A"]
    with at(today):
        version = upload(lead, document, pdf, "2")
        submit(lead, document, version)
        approve(approver_one, document, version)
        services.schedule_version(
            actor=lead,
            document=fresh(document),
            version_id=version.pk,
            effective_from=today,
            expected_revision=fresh(document).revision,
            reason="Release the approved document for use.",
        )
    row = {r["Number"]: r for r in rows_of(signed_in_lead.get(export_url()))}["SOP-A-001"]
    assert row["Version in effect"] == "2"
    assert row["Last review"] == row["Last review outcome"] == ""
    assert row["Approved on"] == iso(today)
    assert Document.objects.get(pk=document.pk).number == "SOP-A-001"
