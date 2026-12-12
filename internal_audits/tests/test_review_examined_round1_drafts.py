"""Drafts from a session limit across audited edits, removals and withdrawals."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from attachments.inspection import inspect_bytes
from core.models import AuditEvent
from internal_audits import services
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db

DIALOG = {"X-VR-Form": "1", "HX-Request": "true"}
NOTE = "Compare both shifts on the synthetic log."


@pytest.fixture
def file_row(running, aud):
    (row,) = go(
        services.add_files,
        aud,
        running,
        description="Handover log",
        files=[inspect_bytes("handover.txt", b"Second shift checked.\n")],
        reason="Keep the supporting evidence.",
    )
    return row


@pytest.fixture
def examined_order(running, aud, lis):
    return go(
        services.link_examined_record,
        aud,
        running,
        system=lis,
        record_type="order",
        identifier="EXAMPLE-ORDER-51",
        display_label="Order from the weekend shift",
        reason="Cite the external evidence.",
    )


@pytest.mark.parametrize("changed", [False, True], ids=["same-revision", "colleague-edited"])
@pytest.mark.parametrize(
    "route", ["examined-add", "examined-record", "examined-remove", "files-add", "file-withdraw"]
)
def test_session_limited_dialog_draft_returns_once_with_its_original_revision(
    route, changed, running, aud, sup, sup2, lis, make_ticket, file_row, examined_order
):
    person = sup2 if route == "file-withdraw" else aud
    editor, colleague = browser(person), browser(sup)
    paths = {
        "examined-remove": (examined_order.pk,),
        "file-withdraw": (file_row.pk,),
    }
    address = url(route, running.pk, *paths.get(route, ()))
    fields = {
        "examined-add": {"kind": "ticket", "number": make_ticket().number, "note": NOTE},
        "examined-record": {
            "system": str(lis.pk),
            "record_type": "accession",
            "identifier": "EXAMPLE-ACC-17",
            "identifier_scheme": "Case",
            "display_label": "Example dispatch sheet",
            "note": NOTE,
        },
        "examined-remove": {"reason": NOTE},
        "files-add": {"description": NOTE},
        "file-withdraw": {"reason": NOTE},
    }[route]
    fields.setdefault("reason", "Cite evidence from the second shift.")
    drawn = editor.get(address, headers=DIALOG)
    original = keep_page(editor, person, drawn, fields)
    if changed:
        submit(colleague, url("questions-add", running.pk), questions="Both shifts recorded?")
    revision = fresh(running).revision

    # Loading the form as a dialog again does not consume the copy for the full-page return.
    assert not editor.get(address, headers=DIALOG).context["kept"].get("restored")
    page = editor.get(address)
    assert page.context["kept"]["restored"]
    assert bool(page.context["kept"]["changed"]) == changed
    controls = PostedControls(page).values
    assert fields.items() <= controls.items()
    assert controls["expected_revision"] == original["expected_revision"]
    assert not editor.get(address).context["kept"].get("restored")
    if route == "files-add":
        assert controls["files"] == ""
        controls["files"] = SimpleUploadedFile("shift-check.txt", b"Checked.\n")

    count = AuditEvent.objects.count()
    answer = editor.post(address, controls)
    if changed:
        assert answer.status_code == 200
        assert services.STALE in answer.context["form"].non_field_errors()
        assert fields.items() <= PostedControls(answer).values.items()
        assert fresh(running).revision == revision
        assert AuditEvent.objects.count() == count
    else:
        assert answer.status_code == 302, answer.context["form"].errors
        assert fresh(running).revision == revision + 1
        assert AuditEvent.objects.count() > count


@pytest.mark.parametrize("route", ["examined-remove", "file-withdraw"])
def test_draft_survives_removal_or_withdrawal_while_the_editor_is_signed_out(
    route, running, sup, sup2, aud, examined_order, file_row
):
    person = sup2 if route == "file-withdraw" else aud
    target = file_row if route == "file-withdraw" else examined_order
    address = url(route, running.pk, target.pk)
    editor, colleague = browser(person), browser(sup)
    reason = "The March copy supersedes the February copy."
    original = keep_page(editor, person, editor.get(address, headers=DIALOG), {"reason": reason})
    submit(colleague, address, reason="The logbook was reviewed on another audit.")
    revision = fresh(running).revision
    events = AuditEvent.objects.count()

    # A new dialog redirects because the action is no longer offered. The browser's saved
    # reason must remain available on the standalone page opened after sign-in.
    dialog = editor.get(address, headers=DIALOG)
    assert dialog.status_code == 204 and dialog["HX-Redirect"] == url("detail", running.pk)
    page = editor.get(address)
    controls = PostedControls(page).values
    assert controls["reason"] == reason
    assert controls["expected_revision"] == original["expected_revision"]
    assert page.context["kept"]["changed"] == "changed"
    refused = editor.post(address, controls)
    assert refused.status_code == 200
    expected = services.STALE if route == "file-withdraw" else services.EXAMINED_GONE
    assert expected in refused.context["form"].non_field_errors()
    assert PostedControls(refused).values["reason"] == reason
    assert editor.get(address).status_code == 302
    assert fresh(running).revision == revision and AuditEvent.objects.count() == events
