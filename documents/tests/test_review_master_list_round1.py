"""Public contract of the master list and its neighboring pages on a synthetic database."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from core.models import AccessRecord, AuditEvent, LabModule
from documents import services, views
from documents.models import APPROVER_CAPABILITIES, Document, DocumentType, Version

from .conftest import grant
from .test_concurrency import in_thread
from .test_review_reviews_round2_period import (
    EVENING,
    MORNING,
    before_midnight,
)
from .test_review_reviews_round2_period import replacement as replacement
from .test_review_reviews_round3_day import cross_midnight_while_reading
from .test_reviews import approve, at, fresh, new_document, schedule, submit, upload
from .test_reviews_round1_resolution import browser

pytestmark = pytest.mark.django_db


def csv_rows(response):
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))


@pytest.fixture
def pending(module_on, lead, team, pdf):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    return fresh(document), fresh(version)


@pytest.fixture
def audiences(lead, admin, tech, agent, make_user, director, no_role, portal):
    ended = grant(make_user("ended", "technical"), "approve_procedures")
    CapabilityEnd.objects.create(
        user=ended,
        permission=ended.user_permissions.get(codename="approve_procedures"),
        ends_at=datetime(2000, 1, 1, tzinfo=UTC),
    )
    return {
        "anonymous": None,
        "inactive": make_user("inactive", "supervisor", is_active=False),
        "no-role": no_role,
        "portal": portal,
        "client-services": agent,
        "account-manager": make_user("manager", "account_manager"),
        "technical": tech,
        "supervisor": lead,
        "admin": admin,
        "procedure": director,
        "ended": ended,
        **{
            kind: grant(make_user(f"holder-{kind}", "technical"), capability)
            for kind, capability in APPROVER_CAPABILITIES.items()
            if kind != DocumentType.PROCEDURE
        },
    }


@pytest.mark.parametrize("verb", ["get", "head", "post"])
def test_roles_on_changed_routes(pending, audiences, client, verb):
    document, version = pending
    routes = {
        "list": reverse("documents:list"),
        "detail": reverse("documents:detail", args=[document.pk]),
        "master-list": reverse("documents:master-list"),
        "version-add": reverse("documents:version-add", args=[document.pk]),
        "version-approve": reverse("documents:version-approve", args=[document.pk, version.pk]),
    }
    for name, user in audiences.items():
        session = browser(user) if user else client
        manager = name in {"supervisor", "admin"}
        for route, url in routes.items():
            result = getattr(session, verb)(url)
            if name in {"anonymous", "inactive"}:
                assert result.status_code == 302 and "/login/" in result.url, (name, route)
            elif route == "master-list" and verb != "get":
                assert result.status_code == 405 and result["Allow"] == "GET"
            elif name in {"no-role", "portal"}:
                assert result.status_code == 403, (name, route)
            elif route == "version-add":
                # An existing draft in review blocks a new upload even for a manager.
                manager_status = 200 if verb == "post" else 302
                assert result.status_code == (manager_status if manager else 403)
            elif route == "version-approve":
                refused = 403 if manager else 404
                assert result.status_code == (200 if name == "procedure" else refused)
            else:
                assert result.status_code == 200, (name, route)
            if verb == "head":
                assert result.content == b""
    assert fresh(version).state == "in_review" and Version.objects.count() == 1


@pytest.mark.parametrize("verb", ["get", "head", "post"])
def test_disabled_routes_for_every_audience(pending, audiences, client, verb):
    document, version = pending
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    for user in audiences.values():
        session = browser(user) if user else client
        for route, args in (
            ("list", []),
            ("master-list", []),
            ("detail", [document.pk]),
            ("version-add", [document.pk]),
            ("version-approve", [document.pk, version.pk]),
        ):
            response = getattr(session, verb)(reverse(f"documents:{route}", args=args))
            assert response.status_code == 404, (verb, route)
            assert "attachment" not in response.get("Content-Disposition", "")


def test_in_review_download_follows_all_four_grants_and_filters(
    audiences, module_on, lead, team, pdf
):
    documents = {}
    for kind in DocumentType.values:
        document = new_document(lead, team, f"DEMO-{kind.upper()}", kind)
        submit(lead, document, upload(lead, document, pdf, label="Draft-7"))
        documents[kind] = document.number
    for name in ("ended", "account-manager", "admin", *DocumentType.values):
        session = browser(audiences[name])
        expected = {documents[name]} if name in documents else set()
        if name == "admin":
            expected = set(documents.values())
        before = AccessRecord.objects.count()
        page = session.get(reverse("documents:list"), {"show": "review", "owner_team": team.pk})
        assert {obj.number for obj in page.context["page_obj"]} == expected
        rows = csv_rows(session.get(page.context["export_url"]))
        assert {row["Number"] for row in rows} == expected
        for row in rows:
            assert row["Status"] == "No version in effect"
            assert row["Version in effect"] == row["Approved by"] == row["Approved on"] == ""
        assert AccessRecord.objects.count() == before


def test_link_preserves_encoded_filters_and_only_applied_values(module_on, lead, team):
    document = services.create_document(
        actor=lead, number="REV-77", title="A & B + C", doc_type="form", owner_team=team
    )
    session = browser(lead)
    filters = {"q": " & B + ", "owner_team": str(team.pk), "doc_type": "form", "show": "every"}
    page = session.get(
        reverse("documents:list"),
        {**filters, "q": ["unused", filters["q"]], "sort": "-title", "page": 7, "per_page": 50},
    )
    link = page.context["export_url"]
    assert parse_qs(urlsplit(link).query) == {k: [v] for k, v in filters.items()}
    assert [item.pk for item in page.context["page_obj"]] == [document.pk]
    assert [row["Number"] for row in csv_rows(session.get(link))] == [document.number]


@pytest.mark.parametrize("start", [" \t", " \r", "\n"], ids=["space-tab", "space-cr", "lf"])
def test_control_prefix_on_plain_text_is_marked_as_documented(module_on, lead, team, start):
    team.name = start + "Example filing"
    team.save(update_fields=["name"])
    new_document(lead, team)
    (row,) = csv_rows(browser(lead).get(reverse("documents:master-list")))
    assert row["Owner team"] == "'" + team.name


def test_real_export_limit_includes_the_boundary_only(module_on, lead, team):
    def record(n):
        return Document(
            number=f"R-{n:05}",
            title="Synthetic index",
            owner_team=team,
            doc_type="form",
            created_by=lead,
        )

    Document.objects.bulk_create((record(n) for n in reversed(range(10_000))), batch_size=1000)
    session = browser(lead)
    url = reverse("documents:master-list")
    rows = csv_rows(session.get(url, {"doc_type": "form"}))
    assert [row["Number"] for row in rows] == [f"R-{n:05}" for n in range(10_000)]
    record(10_000).save()
    refused = session.get(url, {"doc_type": "form"}, follow=True)
    assert refused.redirect_chain == [(reverse("documents:list") + "?doc_type=form", 302)]
    assert b"at most 10,000 documents" in refused.content


def test_midnight_filename_and_version_share_the_date_of_the_reading(
    replacement, lead, monkeypatch
):
    document, old, new = replacement
    before = before_midnight()
    with at(before):
        session = browser(lead)
    cross_midnight_while_reading(monkeypatch, before)
    url = reverse("documents:master-list")
    evening_file = session.get(url)
    (old_row,) = csv_rows(evening_file)
    assert old_row["Number"] == document.number and old_row["Version in effect"] == old.label
    assert old_row["Next review"] == services.add_months(old.effective_from, 1).isoformat()
    morning_file = session.get(url)
    (new_row,) = csv_rows(morning_file)
    assert new_row["Version in effect"] == new.label
    assert new_row["Next review"] == services.add_months(MORNING, 1).isoformat()
    assert f"-{MORNING:%Y%m%d}-" in morning_file["Content-Disposition"]
    assert f"-{EVENING:%Y%m%d}-" in evening_file["Content-Disposition"]


def test_approved_on_in_the_grid_matches_the_laboratory_day_in_the_download(
    module_on, lead, director, team, pdf, settings
):
    settings.TIME_ZONE = "America/New_York"
    document = new_document(lead, team)
    with at(before_midnight()):
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        approve(director, document, version)
        schedule(lead, document, version, EVENING)
        session = browser(lead)
        with timezone.override(UTC):
            listing = session.get(reverse("documents:list"))
            (row,) = csv_rows(session.get(listing.context["export_url"]))
    assert row["Approved on"] == EVENING.isoformat()
    html = listing.content.decode()
    approval_cell = html.split(f">{director.username}</span><br><time", 1)[1].split("</time>", 1)[0]
    assert approval_cell.split(">")[-1] == row["Approved on"]


@pytest.mark.django_db(transaction=True)
def test_export_keeps_one_snapshot_when_a_title_is_edited_in_another_transaction(
    module_on, lead, team, monkeypatch
):
    doc = new_document(lead, team)
    reader = browser(lead)
    editor = browser(lead)
    edit_url = reverse("documents:edit", args=[doc.pk])
    edit_form = editor.get(edit_url).context["form"]
    original = views._listed

    def edit():
        response = editor.post(
            edit_url,
            {
                "reason": "Correct the details of the synthetic document.",
                "title": "New filing title",
                "owner_team": team.pk,
                "expected_revision": edit_form["expected_revision"].value(),
            },
        )
        assert response.status_code == 302

    def while_reading(user, day):
        query = original(user, day)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(in_thread(edit)).result(timeout=20)
        return query

    with monkeypatch.context() as patch:
        patch.setattr(views, "_listed", while_reading)
        (old,) = csv_rows(reader.get(reverse("documents:master-list")))
    (current,) = csv_rows(reader.get(reverse("documents:master-list")))
    assert old["Title"] == doc.title and current["Title"] == "New filing title"
    event = AuditEvent.objects.get(action="document.edited", object_id=str(doc.pk))
    assert event.after["title"] == current["Title"]


def test_export_keeps_genuine_approvals_and_reviews_with_different_process_clocks(
    module_on, lead, director, team, pdf
):
    from .test_reviews import review

    document = new_document(lead, team)
    day = services.laboratory_today()
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    with at(day + timedelta(days=2)):
        approve(director, document, version)
    with at(day - timedelta(days=1)):
        schedule(lead, document, version, day - timedelta(days=1))
    with at(day + timedelta(days=1)):
        review(director, document, version)
    with at(day):
        (row,) = csv_rows(browser(lead).get(reverse("documents:master-list")))
    assert row["Version in effect"] == version.label
    assert row["Approved by"] == director.username
    assert row["Approved on"] == (day + timedelta(days=2)).isoformat()
    assert row["Last review"] == (day + timedelta(days=1)).isoformat()
    assert row["Last review outcome"] == "No change needed"


def test_due_window_and_retirement_keep_only_the_current_versions_review(
    module_on, lead, director, team, pdf
):
    from datetime import date

    from .test_reviews import in_effect, review, set_period

    first = date(2027, 1, 1)
    due = date(2027, 2, 1)
    document = new_document(lead, team)
    with at(first):
        version = in_effect(lead, director, document, pdf, day=first)
        set_period(lead, document, 1)
        review(director, document, version)
    url = reverse("documents:master-list")
    for day, status, listed in (
        (first, "Not yet due", False),
        (first + timedelta(days=1), "Due", True),
        (due, "Due", True),
        (due + timedelta(days=1), "Overdue", True),
    ):
        with at(day):
            session = browser(lead)
            (row,) = csv_rows(session.get(url))
            assert row["Last review"] == first.isoformat()
            assert row["Next review"] == due.isoformat()
            assert row["Review status"] == status
            assert bool(csv_rows(session.get(url, {"show": "due"}))) is listed
    with at(due):
        services.retire_document(
            actor=lead,
            document=document,
            expected_revision=fresh(document).revision,
            reason="End of use.",
            retired_on=due + timedelta(days=1),
        )
        (retiring,) = csv_rows(browser(lead).get(url))
        assert retiring["Version in effect"] == version.label
        assert retiring["Last review"] == first.isoformat()
        assert retiring["Last review outcome"] == "No change needed"
        assert retiring["Review status"] == retiring["Next review"] == ""
    with at(due + timedelta(days=1)):
        (retired,) = csv_rows(browser(lead).get(url, {"show": "retired"}))
        assert retired["Review period (months)"] == "1"
        assert retired["Retired from"] == (due + timedelta(days=1)).isoformat()
        assert retired["Last review"] == retired["Last review outcome"] == ""
