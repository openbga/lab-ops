"""Ticket history links signed decisions only to the answers the signer saw."""

import csv
import io

import pytest

from approvals import workflow
from approvals.tests.test_runtime import correct, details, step, waiting
from approvals.tests.test_signed_decisions import decision
from core import history, signoffs

from .conftest import PATIENT_SENTINEL
from .test_record_history import url
from .test_values import portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def signatures(client, ticket):
    response = client.post(url(ticket, "csv"))
    assert response.status_code == 200
    body = b"".join(response.streaming_content).decode("utf-8-sig")
    rows = csv.DictReader(io.StringIO(body))
    return [row for row in rows if row["Row type"] == "Signature"], body


def test_signature_tracks_exact_revision_even_if_values_are_restored(
    client, agent, admin, pickup, portal_user
):
    step(pickup, 1, admin, require_signature=True)
    ticket = portal_raise(portal_user, pickup, {"count": 1, "patient": PATIENT_SENTINEL})
    first = waiting(ticket)
    ticket = workflow.sign_decision(
        **{**decision(ticket, admin), "outcome": "changes", "reason": "Private decision reason"}
    )
    correct(ticket, agent, count=2)
    correct(ticket, agent, count=1)
    record = history.read_history(agent, "ticket-form", ticket.pk)
    (signed,) = record.signatures
    assert signed.id == first.end.sign_off_id
    assert signed.intact and signed.action == "Review 1 · Approved with changes"
    assert [entry.signatures for entry in record.entries] == [(signed,), (), ()]
    client.force_login(agent)
    rows, body = signatures(client, ticket)
    (row,) = rows
    assert row["Revision"] == "1"
    assert row["Action"] == signed.action
    assert row["Signature checksum"] == signed.checksum
    assert row["Signature verification"] == "Verified"
    for copy in (
        body,
        client.get(url(ticket)).content.decode(),
        b"".join(client.post(url(ticket, "print")).streaming_content).decode(),
    ):
        assert signed.checksum in copy and signed.action in copy
        assert PATIENT_SENTINEL not in copy
        assert "Private decision reason" not in copy


def test_reclassification_never_guesses_a_different_revision(client, agent, admin, pickup):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    correct(ticket, agent, tracking="Later withheld")
    workflow.sign_decision(**decision(ticket, admin))
    pickup.fields.filter(key="tracking").update(holds_patient_information=True)
    record = history.read_history(agent, "ticket-form", ticket.pk)
    (signed,) = record.signatures
    assert signed.intact and not record.missing_signature
    assert len(record.entries) == 1 and not record.entries[0].signatures
    client.force_login(agent)
    rows, body = signatures(client, ticket)
    assert rows[0]["Revision"] == ""
    assert "Later withheld" not in body and signed.checksum in body


def test_multiple_decisions_can_sign_one_revision(client, agent, admin, pickup):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    first = waiting(ticket)
    ticket = workflow.sign_decision(
        **{**decision(ticket, admin), "outcome": "declined", "reason": "Capacity"}
    )
    ticket = workflow.ask_again(**details(ticket, admin, first), reason="Capacity available")
    workflow.sign_decision(**decision(ticket, admin))
    client.force_login(agent)
    rows, _ = signatures(client, ticket)
    assert [(r["Revision"], r["Action"]) for r in rows] == [
        ("1", "Review 1 · Declined"),
        ("1", "Review 1 · Approved"),
    ]


def test_failed_link_verification_withholds_signer_and_blocks_exports(
    client, agent, admin, pickup, monkeypatch
):
    step(pickup, 1, admin, require_signature=True)
    ticket = staff_raise(agent, pickup, {"count": 1})
    workflow.sign_decision(**decision(ticket, admin))
    monkeypatch.setattr(signoffs, "intact", lambda row: False)
    client.force_login(agent)
    page = client.get(url(ticket))
    assert page.status_code == 200 and page.context["export_blocked"]
    assert page.context["history"].missing_signature and not page.context["signature_rows"]
    assert b"A signature could not be verified." in page.content
    for kind in ("print", "csv"):
        response = client.post(url(ticket, kind))
        assert response.status_code == 302 and response.url == url(ticket)
