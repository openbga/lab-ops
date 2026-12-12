"""Synthetic regression cases for the evidence shown to auditors and their manager."""

import hashlib

import pytest
from django.db import transaction
from django.urls import reverse

from attachments.inspection import inspect_bytes
from core import signoffs
from core.models import AuditEvent, LabModule, SignOff
from desk.tests.test_review_assignment_lock_order_verify3 import Session
from internal_audits import services
from internal_audits.models import ExaminedRecord
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign
from internal_audits.tests.test_examined import add, record_args
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_review_audits_round1_forms import browser, open_form, submit
from links import services as link_services
from nonconformance import capa_services
from nonconformance.signing import SIGNED_CHANGED

pytestmark = pytest.mark.django_db

SUMMARY = "The receiving records agree with the handover log."


def signature(audit, stage):
    audit = fresh(audit)
    pk = audit.report_sign_off_id if stage == "report" else audit.acknowledgement_sign_off_id
    entry = SignOff.objects.get(pk=pk)
    assert signoffs.intact(entry)
    return signoffs.signed(entry)["record"]


# Adopted (round 1) as a documented limit (docs/architecture.md, internal audits; the Remove page's
# help): a record examined is removed as its number or identifier names it; its label, title or
# subject changed elsewhere after the form was drawn does not make the form stale.
@pytest.mark.xfail(
    strict=True, reason="Documented limit: removal is decided on the record's identity"
)
def test_remove_rechecks_the_examined_link_label_shown_to_the_auditor(running, aud, sup, lis):
    examined = go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis),
        reason="Cite the external evidence.",
    )
    auditor, editor = browser(aud), browser(sup)
    remove = url("examined-remove", running.pk, examined.pk)
    page = auditor.get(remove)
    assert examined.link.display_label in main(page)
    edit = reverse("link_records:link-edit", args=[examined.link_id])
    submit(editor, edit, display_label="Handover worksheet B", reason="Corrected the label.")

    reason = "The first worksheet was entered by mistake."
    response = auditor.post(remove, {**form_inputs(page), "reason": reason})
    assert fresh(examined).removed_at is None, "The old Remove form removed the relabelled record"
    assert response.status_code == 200
    assert reason in main(response)


@pytest.mark.parametrize("stage", ["report", "acknowledge"])
@pytest.mark.parametrize("field", ["label", "system"])
@pytest.mark.parametrize("first", ["rename", "signature"])
@pytest.mark.django_db(transaction=True)
def test_signing_and_renaming_an_examined_record_in_separate_transactions(
    running, aud, sup, sup2, manager, admin, lis, stage, field, first
):
    examined = go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis),
        reason="Cite the external evidence.",
    )
    if stage == "acknowledge":
        prepare_and_sign(sup, running, summary=SUMMARY)
    else:
        go(
            services.prepare_report,
            sup,
            running,
            summary=SUMMARY,
            reason="The team has completed its review.",
        )
    signer = sup2 if stage == "report" else manager
    client = browser(signer)
    address = url(stage, running.pk)
    shown = open_form(client, address)
    before = SignOff.objects.count()
    old_name = examined.link.display_label if field == "label" else lis.name
    new_name = "Synthetic receiving worksheet" if field == "label" else "Receiving archive"

    def rename():
        if field == "system":
            return link_services.update_system(
                actor=admin,
                system_id=lis.pk,
                expected_revision=lis.revision,
                name=new_name,
                reason="New name on the laboratory inventory.",
            )
        return link_services.update_link(
            actor=aud,
            link_id=examined.link_id,
            expected_revision=examined.link.revision,
            display_label=new_name,
            reason="New name on the laboratory inventory.",
        )

    def sign():
        values = {
            "actor": signer,
            "audit": running,
            "expected_revision": int(shown["expected_revision"]),
            "shown_digest": shown["shown_digest"],
            "password_hash": signer.password,
        }
        if stage == "report":
            return services.sign_report(**values, reason="The findings support the report.")
        return services.acknowledge(**values, reason="I have reviewed the approved report.")

    if first == "signature":
        with transaction.atomic():
            sign()
            worker = Session(rename).start()
            waiting = worker.waiting_or_ended()
        assert worker.join() == "done", worker.error
        expected = old_name
    else:
        with transaction.atomic():
            rename()
            worker = Session(sign).start()
            waiting = worker.waiting_or_ended()
        assert worker.join() == "refused", worker.error
        assert worker.error.messages == [SIGNED_CHANGED]
        assert SignOff.objects.count() == before
        page = client.get(address)
        assert new_name in main(page)
        data = {
            **form_inputs(page),
            "confirm_username": signer.username,
            "confirm_password": PASSWORD,
        }
        assert client.post(address, data).status_code == 302
        expected = new_name
    assert waiting == "waiting"
    assert signature(running, stage)["examined"][0]["record"][field] == expected
    if stage == "acknowledge":
        assert signature(running, "report")["examined"][0]["record"][field] == old_name


@pytest.mark.django_db(transaction=True)
def test_two_auditors_listing_different_records_from_the_same_revision(running, aud, sup, lis):
    revision = fresh(running).revision

    def record(actor, number):
        return services.link_examined_record(
            actor=actor,
            audit=running,
            expected_revision=revision,
            **record_args(lis, identifier=number, display_label=number),
            reason="Cite the external evidence.",
        )

    with transaction.atomic():
        first = record(aud, "ORDER-OPENING")
        worker = Session(lambda: record(sup, "ORDER-CLOSING")).start()
        waiting = worker.waiting_or_ended()
    assert worker.join() == "refused", worker.error
    assert waiting == "waiting"
    assert worker.error.messages == [services.STALE]
    assert list(ExaminedRecord.objects.filter(audit=running)) == [first]
    assert AuditEvent.objects.filter(action="internal_audit.examined_added").count() == 1
    assert not lis.links.filter(identifier="ORDER-CLOSING").exists()


def test_both_signatures_keep_examined_numbers_without_current_titles(
    running, sup, sup2, manager, aud, make_document
):
    capa = capa_services.raise_capa(
        actor=sup, title="Synthetic second check", problem="Handover needs a check.", origin="audit"
    )
    document = make_document(number="QM-ONE", effective=False)
    add(aud, running, "quality", capa.number)
    add(aud, running, "document", document.number)
    LabModule.objects.filter(key__in=["documents", "nonconformance"]).update(is_enabled=False)

    go(
        services.prepare_report,
        sup,
        running,
        summary=SUMMARY,
        reason="The team has completed its review.",
    )
    for stage, signer in (("report", sup2), ("acknowledge", manager)):
        client = browser(signer)
        address = url(stage, running.pk)
        page = client.get(address)
        body = main(page)
        for number in (capa.number, document.number):
            assert number in body
        for title in (capa.title, document.title):
            assert title not in body
        fields = {
            **form_inputs(page),
            "confirm_username": signer.username,
            "confirm_password": PASSWORD,
        }
        assert client.post(address, fields).status_code == 302
        rows = signature(running, stage)["examined"]
        assert [(r["kind"], r["number"], r["version"]) for r in rows] == [
            ("CAPA", capa.number, ""),
            ("Controlled document", document.number, ""),
        ]


def test_file_withdrawn_after_the_manager_opened_the_page_keeps_each_signature(
    running, aud, sup, manager
):
    data = b"08:00 handover complete\n"
    name = "handover-log.txt"
    description = "Morning handover sheet"
    (attachment,) = go(
        services.add_files,
        aud,
        running,
        files=[inspect_bytes(name, data)],
        description=description,
        reason="Keep the supporting evidence.",
    )
    lead, reader = browser(sup), browser(manager)
    prepare_and_sign(sup, running, summary=SUMMARY)
    address = url("acknowledge", running.pk)
    drawn = open_form(reader, address)
    submit(lead, url("file-withdraw", running.pk, attachment.pk), reason="A clearer copy exists.")
    refusal = reader.post(
        address, {**drawn, "confirm_username": manager.username, "confirm_password": PASSWORD}
    )
    assert refusal.status_code == 200
    assert services.STALE in main(refusal)
    assert "(withdrawn)" in main(refusal)
    assert fresh(running).acknowledgement_sign_off_id is None
    assert (
        reader.post(
            address,
            {
                **form_inputs(refusal),
                "confirm_username": manager.username,
                "confirm_password": PASSWORD,
            },
        ).status_code
        == 302
    )

    for stage, withdrawn in (("report", False), ("acknowledge", True)):
        assert signature(running, stage)["files"] == [
            {
                "id": attachment.pk,
                "name": name,
                "description": description,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "withdrawn": withdrawn,
            }
        ]


@pytest.mark.parametrize("stage", ["report", "acknowledge"])
def test_signer_joining_the_ticket_team_must_review_the_newly_visible_number(
    make_audit, make_ticket, aud, sup, manager, quality_team, stage, allow_lead_signature
):
    from teams.services import add_member

    audit = make_audit(lead=aud, auditors=[sup])
    for actor in (aud, sup):
        go(
            services.state_independence,
            actor,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
    go(services.start, aud, audit, reason="The audit team is ready to begin.")
    ticket = make_ticket(restricted=True)
    add(sup, audit, "ticket", ticket.number)
    if stage == "acknowledge":
        prepare_and_sign(aud, audit, summary=SUMMARY)
    else:
        go(
            services.prepare_report,
            aud,
            audit,
            summary=SUMMARY,
            reason="The team has completed its review.",
        )
    signer = aud if stage == "report" else manager
    client = browser(signer)
    address = url(stage, audit.pk)
    page = client.get(address)
    assert ticket.number not in main(page)
    before = SignOff.objects.count()

    add_member(actor=sup, team=quality_team, user=signer)
    fields = form_inputs(page)
    refusal = client.post(
        address, {**fields, "confirm_username": signer.username, "confirm_password": PASSWORD}
    )
    assert refusal.status_code == 200
    assert refusal.context["refused"] == SIGNED_CHANGED
    assert ticket.number in main(refusal)
    assert SignOff.objects.count() == before
    revised = {
        **form_inputs(refusal),
        "confirm_username": signer.username,
        "confirm_password": PASSWORD,
    }
    if stage == "report":
        assert refusal.context["facts"]["report"]["summary"] == SUMMARY
    assert client.post(address, revised).status_code == 302
    assert [item["number"] for item in signature(audit, stage)["examined"]] == [ticket.number]
