"""Neighbour checks of the round 1 resolution of the master list review: the approval check of
migration documents 0003 against direct SQL, the column's default for an insert that leaves it
out, the laboratory's day of an approval under any activated zone, the cells written as text and
the day the export's file names."""

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from documents import views
from documents.models import Version, VersionState

from .test_reading import add
from .test_reviews import approve, at, fresh, new_document, schedule, submit, upload
from .test_reviews_round1_resolution import browser

pytestmark = pytest.mark.django_db
LAB = ZoneInfo("America/New_York")


def csv_rows(response):
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))


def _sign(signer, version, **reading):
    """A sign-off of `version` meaning Approved whose signed version facts carry `reading`
    (needs_reading=<value>) or leave it out (no keyword)."""
    facts = {"document": {"id": version.document_id}, "version": {"id": version.pk, **reading}}
    with transaction.atomic():
        return signoffs.sign(
            signer=signer,
            meaning="approved",
            record_type="documents.version",
            record_id=version.pk,
            facts=facts,
        )


def _approve_directly(version, sign_off):
    """Mark `version` approved with `sign_off`, as a service of any release would."""
    with transaction.atomic():
        Version.objects.filter(pk=version.pk).update(
            state=VersionState.APPROVED, approval_id=sign_off.pk
        )


@pytest.fixture
def in_review(module_on, lead, team, pdf):
    def make(needs_reading):
        document = new_document(lead, team)
        version = add(lead, document, pdf, needs_reading=needs_reading)
        submit(lead, document, version)
        return fresh(version)

    return make


@pytest.mark.parametrize(
    ("answer", "signed", "refused"),
    [
        (True, {"needs_reading": True}, False),
        (False, {"needs_reading": False}, False),
        (True, {}, False),  # the previous release, approving the default answer
        (False, {}, True),  # the previous release cannot approve "no new reading needed"
        (True, {"needs_reading": False}, True),
        (False, {"needs_reading": True}, True),
        (True, {"needs_reading": None}, True),
        (False, {"needs_reading": None}, True),
        (True, {"needs_reading": "true"}, True),  # a string is not the answer
    ],
)
def test_an_approval_is_signed_with_the_versions_answer(
    in_review, director, answer, signed, refused
):
    version = in_review(answer)
    sign_off = _sign(director, version, **signed)
    if refused:
        with pytest.raises(DatabaseError, match="signed with"):
            _approve_directly(version, sign_off)
        assert fresh(version).approval_id is None
    else:
        _approve_directly(version, sign_off)
        assert fresh(version).approval_id == sign_off.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("signed", [{}, {"needs_reading": None}])
def test_a_version_uploaded_before_the_question_is_approved_with_or_without_it(
    module_on, lead, director, team, pdf, signed
):
    """A version whose answer is not recorded (None) is approved whether the signed facts leave
    the answer out (the previous release) or carry null (this release, services.signed_facts)."""
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=True)
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE documents_version DISABLE TRIGGER document_version_reading")
        try:
            cursor.execute(
                "UPDATE documents_version SET needs_reading = NULL WHERE id = %s", [version.pk]
            )
        finally:
            cursor.execute("ALTER TABLE documents_version ENABLE TRIGGER document_version_reading")
    submit(lead, document, version)
    sign_off = _sign(director, fresh(version), **signed)
    _approve_directly(version, sign_off)
    assert fresh(version).approval_id == sign_off.pk and fresh(version).needs_reading is None


def test_other_changes_to_an_approved_version_are_not_checked_again(in_review, lead, director):
    """The check is of the approval being set: scheduling an approved version that needs no new
    reading, signed with that answer, goes on as before."""
    version = in_review(False)
    document = version.document
    approve(director, document, version)
    schedule(lead, document, version, timezone.localdate())
    assert fresh(version).effective_from == timezone.localdate()
    assert signoffs.signed(fresh(version).approval)["record"]["version"]["needs_reading"] is False


def test_an_insert_that_leaves_the_answer_out_records_yes(module_on, lead, team, pdf):
    """The column's default: a worker of the previous release inserts without the column."""
    document = new_document(lead, team)
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO documents_version (document_id, label, change_summary, state,"
            " original_name, extension, content_type, size, sha256, created_by_id, created_at,"
            " withdrawal_reason) VALUES (%s, 'A', 'First issue.', 'draft', 'a.pdf', 'pdf',"
            " 'application/pdf', %s, %s, %s, now(), '') RETURNING id, needs_reading",
            [document.pk, pdf.size, pdf.sha256, lead.pk],
        )
        _, answer = cursor.fetchone()
    assert answer is True


def test_an_insert_with_an_explicit_null_is_refused(module_on, lead, team, pdf):
    document = new_document(lead, team)
    with pytest.raises(DatabaseError, match="records whether people need to read it"):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO documents_version (document_id, label, change_summary, state,"
                " original_name, extension, content_type, size, sha256, created_by_id,"
                " created_at, withdrawal_reason, needs_reading) VALUES (%s, 'A', 'First issue.',"
                " 'draft', 'a.pdf', 'pdf', 'application/pdf', %s, %s, %s, now(), '', NULL)",
                [document.pk, pdf.size, pdf.sha256, lead.pk],
            )


# ------------------------------------------------------------------------------ approval day


@pytest.mark.parametrize("zone", [UTC, ZoneInfo("Asia/Tokyo"), ZoneInfo("Pacific/Honolulu")])
@pytest.mark.parametrize(
    ("signed_at", "day"),
    [
        (datetime(2027, 3, 31, 23, 59, 58, tzinfo=LAB), "2027-03-31"),
        (datetime(2027, 4, 1, 0, 0, 2, tzinfo=LAB), "2027-04-01"),
    ],
)
def test_the_list_and_the_export_give_the_laboratorys_day_of_the_approval(
    module_on, lead, director, team, pdf, settings, zone, signed_at, day
):
    settings.TIME_ZONE = "America/New_York"
    document = new_document(lead, team)
    with at(signed_at):
        version = upload(lead, document, pdf)
        submit(lead, document, version)
        approve(director, document, version)
        schedule(lead, document, version, signed_at.astimezone(LAB).date())
    later = signed_at + timedelta(days=2)
    with at(later):
        session = browser(lead)
        with timezone.override(zone):
            listing = session.get(reverse("documents:list"))
            (row,) = csv_rows(session.get(listing.context["export_url"]))
    assert row["Approved on"] == day
    html = listing.content.decode()
    assert f'<time class="vr-muted small" datetime="{day}">{day}</time>' in html


# ------------------------------------------------------------------------------ cells


@pytest.mark.parametrize(
    "text",
    [
        "=SUM(A1)",
        "  =SUM(A1)",
        "+cmd",
        "-1",
        "@sum",
        "\tExample",
        " \tExample",
        "\rExample",
        "  \rExample",
        "\nExample",
        " \nExample",
        " =SUM(A1)",
        "＝SUM(A1)",
        " ＋1",
    ],
)
def test_cells_a_spreadsheet_would_read_as_formulas_get_an_apostrophe(text):
    assert views._cell(text) == "'" + text


@pytest.mark.parametrize("text", ["Example", " Example", "SOP-CHEM-012", "Dana Example", "", None])
def test_plain_cells_are_unchanged(text):
    assert views._cell(text) == ("" if text is None else text)


def test_an_owner_team_starting_with_a_line_feed_is_exported_as_text(module_on, lead, team):
    team.name = "\nExample team"
    team.save(update_fields=["name"])
    new_document(lead, team)
    (row,) = csv_rows(browser(lead).get(reverse("documents:master-list")))
    assert row["Owner team"] == "'\nExample team"


def test_the_export_and_the_page_name_the_same_signer(module_on, lead, director, team, pdf):
    """The signer's name in both is the sign-off's, as signed."""
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approve(director, document, version)
    schedule(lead, document, version, timezone.localdate())
    signed = SignOff.objects.get(pk=fresh(version).approval_id)
    session = browser(lead)
    (row,) = csv_rows(session.get(reverse("documents:master-list")))
    assert row["Approved by"] == signed.signer_name
    assert json.loads(signed.content)["signer"]["name"] == signed.signer_name


# ------------------------------------------------------------------------------ round 2 neighbours


@pytest.mark.parametrize(
    "text",
    [
        "\xa0\tExample",
        " \nExample",
        " \xa0\rExample",
        "\xa0=SUM(A1)",
        "  +1",
        "\x0b@sum",
        "　-1",
        "\t\n=1",
    ],
)
def test_cells_after_any_leading_white_space_get_an_apostrophe(text):
    assert views._cell(text) == "'" + text


@pytest.mark.parametrize("text", ["\xa0Example", " Example filing", " \xa0 Example", "A\n=1"])
def test_plain_cells_after_white_space_are_unchanged(text):
    assert views._cell(text) == text


def _uploaded_line(session, document):
    page = session.get(reverse("documents:detail", args=[document.pk]))
    return [row["detail"] for row in page.context["history"] if row["title"] == "Version uploaded"]


@pytest.mark.django_db(transaction=True)  # the event commits before its table is altered
@pytest.mark.parametrize("answer", [True, False])
def test_the_history_names_the_answer_of_an_event_written_without_it(
    module_on, lead, team, pdf, answer
):
    """An upload event without the answer (the previous release's) takes the version's recorded
    answer; an event with it keeps its own."""
    from core.models import AuditEvent

    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=answer)
    event = AuditEvent.objects.filter(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_added",
    )
    stripped = {k: v for k, v in event.get().after.items() if k != "needs_reading"}
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_auditevent DISABLE TRIGGER USER")
        try:
            event.update(after=stripped)
        finally:
            cursor.execute("ALTER TABLE core_auditevent ENABLE TRIGGER USER")
    label = "people need to read it" if answer else "no new reading needed"
    assert _uploaded_line(browser(lead), document) == [f"Version {version.label}, {label}"]


@pytest.mark.django_db(transaction=True)
def test_the_history_adds_nothing_for_a_version_uploaded_before_the_question(
    module_on, lead, team, pdf
):
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=True)
    from core.models import AuditEvent

    event = AuditEvent.objects.filter(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_added",
    )
    stripped = {k: v for k, v in event.get().after.items() if k != "needs_reading"}
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_auditevent DISABLE TRIGGER USER")
        cursor.execute("ALTER TABLE documents_version DISABLE TRIGGER document_version_reading")
        try:
            event.update(after=stripped)
            cursor.execute(
                "UPDATE documents_version SET needs_reading = NULL WHERE id = %s", [version.pk]
            )
        finally:
            cursor.execute("ALTER TABLE documents_version ENABLE TRIGGER document_version_reading")
            cursor.execute("ALTER TABLE core_auditevent ENABLE TRIGGER USER")
    assert _uploaded_line(browser(lead), document) == [f"Version {version.label}"]


def test_the_approved_by_cell_names_its_column_for_a_phone_without_script(
    module_on, lead, director, team, pdf
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approve(director, document, version)
    schedule(lead, document, version, timezone.localdate())
    html = browser(lead).get(reverse("documents:list")).content.decode()
    assert '<td data-vr-label="Approved by" class="vr-wrap">' in html
