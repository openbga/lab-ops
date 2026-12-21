"""Exercise the shared readers against real aggregate revisions and PostgreSQL locks."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event

import pytest
from django.db import connections, transaction
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse

from accounts.roles import has_role, require_role
from core import history, modules, record_history_views, signoffs
from core.audit import record_event
from core.models import AuditEvent, LabModule, RecordRevision, SignOff
from teams.models import Team

pytestmark = pytest.mark.django_db
FAMILY = "nc"
DESCRIPTION = "The same procedure appears on both revisions."
PREVIOUS = "Rinse unit"
CURRENT = "  ＝Synthetic, <script>alert(1)</script>\nSecond line"
REASON = "One intake label was transcribed incorrectly."


@pytest.fixture
def adapter(monkeypatch):
    def authorize(actor, pk):
        modules.require_enabled("nonconformance")
        require_role(actor, "supervisor", "technical")
        record = get_object_or_404(history.locked(Team.objects.all()), pk=pk)
        return history.Subject(record, record.name, reverse("teams:team-detail", args=[pk]))

    def fields(record):
        return {
            "Name": record.name,
            "Procedure": record.description,
            "Internal reference": record.slug,
        }

    def events(record):
        return AuditEvent.objects.filter(
            object_type=record._meta.label_lower,
            object_id=str(record.pk),
            action__startswith="history_test.",
        )

    def signatures(record):
        return SignOff.objects.filter(
            record_type=record._meta.label_lower,
            record_id=record.pk,
        )

    def project(actor, record, values):
        if not has_role(actor, "supervisor"):
            values.pop("Internal reference", None)
        return values

    synthetic = history.Adapter("Synthetic record", authorize, fields, events, signatures, project)
    monkeypatch.setattr(history, "_adapter", lambda family: synthetic)
    return synthetic


@pytest.fixture
def module_on():
    return LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)


def _url(route, record):
    return reverse(f"record_history:{route}", args=[FAMILY, record.pk])


@transaction.atomic
@history.change
def _create(*, actor):
    record = Team.objects.create(slug="internal-synthetic", name=PREVIOUS, description=DESCRIPTION)
    history.track(FAMILY, record, created=True)
    record_event(actor=actor, action="history_test.created", obj=record)
    return record


@transaction.atomic
@history.change
def _rename(*, actor, record, name, reason, signed=False):
    record = Team.objects.select_for_update().get(pk=record.pk)
    history.track(FAMILY, record)
    record.name = name
    record.save(update_fields=["name"])
    record_event(actor=actor, action="history_test.renamed", obj=record, reason=reason)
    if signed:
        _sign(actor, record)
    return record


def _sign(actor, record):
    return signoffs.sign(
        signer=actor,
        record_type=record._meta.label_lower,
        record_id=record.pk,
        facts={"name": record.name},
        meaning=SignOff.Meaning.APPROVED,
    )


@pytest.fixture
def revisions(staff, adapter, module_on):
    actor = staff("history_supervisor", "supervisor")
    actor.first_name = "Recorded operator"
    actor.save(update_fields=["first_name"])
    record = _create(actor=actor)
    with transaction.atomic():
        legacy = _sign(actor, record)
    record = _rename(actor=actor, record=record, name="Rinse bench", reason="Review.", signed=True)
    record = _rename(actor=actor, record=record, name=CURRENT, reason=REASON)
    return actor, record, legacy


def test_comparison_shows_authorized_complete_values(client, staff, revisions):
    actor, record, legacy = revisions
    actor.first_name = "Renamed operator"
    actor.save(update_fields=["first_name"])
    client.force_login(staff("history_technician", "technical"))
    response = client.get(_url("detail", record), {"earlier": 2, "later": 3})
    body = response.content.decode()
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert '<th scope="col">Revision 2</th>' in body
    assert '<th scope="col">Revision 3</th>' in body
    assert body.count(DESCRIPTION) == 4  # current, both compared values and creation
    assert "Rinse bench" in body and "&lt;script&gt;" in body and "<script>alert" not in body
    assert REASON in body and "Recorded operator" in body and "Renamed operator" not in body
    assert f"Signature {legacy.pk} · Revision unavailable" in body
    assert "Revision 2 · Verified" in body
    assert "Internal reference" not in body and "internal-synthetic" not in body
    assert not AuditEvent.objects.filter(action=record_history_views.EXPORT_ACTION).exists()


@pytest.mark.parametrize(
    ("choices", "expected_error"),
    [
        ({"earlier": 1, "later": 555}, "Choose a listed revision."),
        ({"earlier": 3, "later": 2}, "Choose a revision after the earlier revision."),
        ({"earlier": 2, "later": 2}, "Choose a revision after the earlier revision."),
    ],
)
def test_invalid_comparison_preserves_valid_choice(client, revisions, choices, expected_error):
    actor, record, _ = revisions
    client.force_login(actor)
    response = client.get(_url("detail", record), choices)
    assert expected_error in response.content.decode()
    assert response.context["comparison_form"]["earlier"].value() == str(choices["earlier"])
    assert response.context["comparison"] is None


def test_signing_preview_starts_after_revision_and_appears_in_the_dialog(revisions):
    actor, record, _ = revisions
    saved = history.read_history(actor, FAMILY, record.pk)
    html = render_to_string(
        "includes/signing_history.html", {"signing_history": saved, "form_dialog": True}
    )
    assert "Changes since the last signature" in html
    assert "Last signature for this action" in html and "Recorded operator" in html
    assert "Revision 3" in html and "Revision 2" not in html and "Revision 1" not in html
    assert REASON in html


def test_signing_preview_distinguishes_a_saved_dash_from_an_empty_field(revisions):
    actor, record, _ = revisions
    record = _rename(actor=actor, record=record, name="–", reason="Enter a dash.")
    record = _rename(actor=actor, record=record, name="", reason="Clear the field.")
    saved = history.read_history(actor, FAMILY, record.pk)
    html = render_to_string("includes/signing_history.html", {"signing_history": saved})
    assert "Entered dash" in html and "Empty field" in html
    assert saved.since[-1].changes == (history.Change("Name", "–", ""),)


def test_exports_read_current_and_prior_values_and_audit_bytes_before_download(
    client, staff, revisions
):
    performer, record, legacy = revisions
    reader = staff("csv_technician", "technical")
    client.force_login(reader)
    before = history.read_history(reader, FAMILY, record.pk)
    signed = before.signed_boundary
    file_response = client.post(_url("csv", record))
    assert file_response.status_code == 200
    assert "attachment" in file_response["Content-Disposition"]
    assert "no-store" in file_response["Cache-Control"]
    event = AuditEvent.objects.get(action=record_history_views.EXPORT_ACTION, after__format="csv")
    assert event.object_type == record._meta.label_lower and event.object_id == str(record.pk)
    assert event.actor == reader
    payload = b"".join(file_response.streaming_content)
    assert sha256(payload).hexdigest() == event.after["sha256"]
    rows = list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))
    [name] = [r for r in rows if r["Row type"] == "Current field" and r["Field"] == "Name"]
    assert name["New value"] == "'" + CURRENT
    assert name["Record ID"] == str(record.pk)
    assert not any(r["Field"] == "Internal reference" for r in rows)
    edits = [r for r in rows if r["Row type"] == "Revision"]
    assert [r["Revision"] for r in edits] == ["1", "2", "3"]
    assert edits[-1]["Reason"] == REASON and edits[-1]["Audit event IDs"]
    [old_sig, new_sig] = [r for r in rows if r["Row type"] == "Signature"]
    assert old_sig["Signature ID"] == str(legacy.pk) and old_sig["Revision"] == ""
    assert new_sig["Signature ID"] == str(signed.id) and new_sig["Revision"] == "2"
    assert new_sig["Signed name"] == "Recorded operator"
    assert new_sig["Signed at"] == signed.at.isoformat()
    assert new_sig["Signed username"] == performer.username
    assert new_sig["Meaning"] == "Approved"

    print_response = client.post(_url("print", record))
    assert print_response.status_code == 200
    assert "inline" in print_response["Content-Disposition"]
    event = AuditEvent.objects.get(action=record_history_views.EXPORT_ACTION, after__format="html")
    report = b"".join(print_response.streaming_content)
    assert sha256(report).hexdigest() == event.after["sha256"]
    text = report.decode()
    assert "Current values" in text and REASON in text and "Recorded operator" in text
    assert "Revision unavailable" in text and f"Signature {signed.id} · Approved" in text
    assert "Internal reference" not in text and "&lt;script&gt;" in text
    after = history.read_history(reader, FAMILY, record.pk)
    assert before.boundary == after.boundary
    assert before.entries == after.entries
    assert RecordRevision.objects.filter(family=FAMILY, record_id=record.pk).count() == 3


def test_old_record_can_export_with_no_revisions(client, staff, adapter, module_on):
    reader = staff("legacy_reader", "technical")
    record = Team.objects.create(slug="legacy-unit", name="Retired rinse unit")
    with transaction.atomic():
        record_event(actor=reader, action="history_test.entered", obj=record)
    client.force_login(reader)
    response = client.post(_url("print", record))
    assert response.status_code == 200
    body = b"".join(response.streaming_content).decode()
    assert "History is incomplete" in body and "Earlier event" in body
    assert "Current values" in body and record.name in body
    assert not RecordRevision.objects.filter(family=FAMILY, record_id=record.pk).exists()


@pytest.mark.parametrize("route", ["print", "csv"])
def test_both_exports_refuse_unverified_signatures(client, revisions, route):
    actor, record, _ = revisions
    SignOff.objects.create(
        signed_by=actor,
        record_type=record._meta.label_lower,
        record_id=record.pk,
        signer_name="Incorrect signer",
        meaning=SignOff.Meaning.APPROVED,
        signed_at=actor.date_joined,
        content="{}",
        checksum="a" * 64,
    )
    client.force_login(actor)
    response = client.post(_url(route, record), follow=True)
    assert not response.streaming
    assert "A signature could not be verified. Export was refused." in response.content.decode()
    assert not AuditEvent.objects.filter(action=record_history_views.EXPORT_ACTION).exists()


def test_refused_and_wrong_method_requests_do_not_export(client, staff, revisions):
    _, record, _ = revisions
    client.force_login(staff("history_outside_scope", "client_services"))
    assert client.get(_url("detail", record)).status_code == 403
    for route in ("print", "csv"):
        assert client.get(_url(route, record)).status_code == 405
        assert client.post(_url(route, record)).status_code == 403
    assert not AuditEvent.objects.filter(action=record_history_views.EXPORT_ACTION).exists()


def test_export_requires_csrf_and_successful_audit_write(monkeypatch, revisions):
    actor, record, _ = revisions
    client = Client(enforce_csrf_checks=True)
    client.force_login(actor)
    assert client.post(_url("csv", record)).status_code == 403
    client.get(_url("detail", record))
    token = client.cookies["csrftoken"].value

    def fail(**kwargs):
        raise RuntimeError("Audit write failed")

    monkeypatch.setattr(record_history_views, "record_event", fail)
    client.raise_request_exception = False
    response = client.post(_url("csv", record), {"csrfmiddlewaretoken": token})
    assert response.status_code == 500 and not response.streaming


@pytest.mark.django_db(transaction=True)
def test_export_waiting_for_a_module_switch_observes_off(client, revisions, monkeypatch, module_on):
    actor, record, _ = revisions
    client.force_login(actor)
    reading = Event()

    def check(key):
        reading.set()
        return modules.lock_enabled(key)

    monkeypatch.setattr(record_history_views, "lock_enabled", check)

    def post_export():
        try:
            return client.post(_url("csv", record)).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            locked = LabModule.objects.select_for_update().get(pk=module_on.pk)
            attempt = pool.submit(post_export)
            assert reading.wait(timeout=10)
            assert not attempt.done()
            locked.is_enabled = False
            locked.save(update_fields=["is_enabled"])
        assert attempt.result(timeout=10) == 404
    assert not AuditEvent.objects.filter(action=record_history_views.EXPORT_ACTION).exists()


@pytest.mark.parametrize("marker", record_history_views.FORMULA_LEADS)
def test_spreadsheet_guard_prefixes_formula_markers_even_after_spaces(marker):
    unsafe = "\u2002 " + marker + "placeholder"
    assert record_history_views._csv_cell(unsafe) == "'" + unsafe
    assert record_history_views._csv_cell("Rinse -16") == "Rinse -16"


def test_display_resolves_only_staff_references_in_one_query(
    staff, client_org, portal_user, django_assert_num_queries
):
    from core.templatetags.history_display import history_display

    first = staff("reviewer1", "technical")
    second = staff("reviewer2", "technical")
    portal = portal_user(client_org)
    first_id, second_id = str(first.pk), str(second.pk)
    changes = (
        history.Change("Manager ID", first_id, second_id),
        history.Change("Team responsible ID", first_id, second_id),
        history.Change("Staff ID", str(portal.pk), "99999999999999999999"),
        history.Change("Auditor IDs", None, f"{first_id}, {second_id}"),
        history.Change("Started", "unavailable", "2026-12-20T14:00:00"),
    )
    with django_assert_num_queries(1):
        shown = history_display("audit", (), changes)["current"]
    assert shown[0] == {
        "field": "Manager",
        "before": f"reviewer1 (#{first_id})",
        "after": f"reviewer2 (#{second_id})",
    }
    assert shown[1]["field"] == "Team responsible ID" and shown[1]["after"] == second_id
    assert shown[2]["before"] == str(portal.pk) and shown[2]["after"] == changes[2].after
    assert shown[3]["after"] == f"reviewer1 (#{first_id}), reviewer2 (#{second_id})"
    assert shown[4]["before"] == "unavailable" and shown[4]["after"] == changes[4].after
    with django_assert_num_queries(0):
        answers = history_display("ticket-form", (), changes)["current"]
    assert answers[0] == {"field": "Manager ID", "before": first_id, "after": second_id}
