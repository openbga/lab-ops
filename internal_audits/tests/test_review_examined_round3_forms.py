"""The selected evidence kind across module changes and a return after session expiry."""

from unittest.mock import Mock

import pytest
from django.http import Http404
from django.urls import reverse
from django.utils.html import escape

from core import modules
from core.models import LabModule
from internal_audits import services
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import nc as nc
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_examined_round1_drafts import DIALOG
from nonconformance import capa_services
from nonconformance import services as nc_services
from nonconformance.tests.test_capa_pages import approved
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db
NOTE = "Compared the signed dispatch sheet."


def switch(admin, key, enabled):
    row = LabModule.objects.get(key=key)
    modules.set_enabled(
        actor=admin,
        key=key,
        enabled=enabled,
        expected_revision=row.revision,
        reason="Synthetic module change.",
    )


@pytest.mark.parametrize("stale", [False, True], ids=["current", "stale"])
@pytest.mark.parametrize("kind", ["ticket", "quality", "document"])
def test_reopening_modules_restores_the_chosen_kind_and_keeps_the_original_revision(
    running, aud, sup, admin, make_ticket, make_document, nc, kind, stale
):
    doc = make_document(effective=False)
    ticket = make_ticket()
    for key in ("documents", "nonconformance"):
        if kind == "ticket":
            switch(admin, key, False)
    address = url("examined-add", running.pk)
    editor = browser(aud)
    drawn = editor.get(address, headers=DIALOG)
    assert "kind" not in PostedControls(drawn).values
    number = {"ticket": ticket.number, "document": doc.number, "quality": nc.number}[kind]
    typed = {
        "kind": kind,
        "number": number,
        "note": NOTE,
        "reason": "Support the audit conclusions.",
    }
    original = keep_page(editor, aud, drawn, typed)
    if kind == "ticket":
        for key in ("documents", "nonconformance"):
            switch(admin, key, True)
    else:
        key = "documents" if kind == "document" else "nonconformance"
        switch(admin, key, False)
        switch(admin, key, True)
    if stale:
        go(
            services.add_questions,
            sup,
            running,
            questions="Which shift signed the sheet?",
            reason="Cover the planned checks.",
        )
    restored = editor.get(address)
    assert restored.context["kept"]["restored"] and not restored.context["kept"]["missed"]
    controls = PostedControls(restored).values
    assert controls["expected_revision"] == original["expected_revision"]
    assert typed.items() <= controls.items()
    response = editor.post(address, controls)
    if stale:
        assert (
            response.status_code == 200
            and services.STALE in response.context["form"].errors["__all__"]
        )
        assert (
            not running.examined.exists()
            and typed.items() <= PostedControls(response).values.items()
        )
    else:
        assert response.status_code == 302
        row = running.examined.get()
        assert (row.kind, services.examined_code(row), row.note) == (
            "nonconformance" if kind == "quality" else kind,
            number,
            NOTE,
        )


@pytest.mark.parametrize("module,kind", [("nonconformance", "quality"), ("documents", "document")])
@pytest.mark.parametrize("headers", [{}, DIALOG], ids=["page", "dialog"])
def test_disabled_kind_error_is_associated_with_the_choice_and_a_retry_checks_it_again(
    running, aud, admin, nc, make_document, headers, module, kind
):
    doc = make_document(effective=False)
    number = doc.number if kind == "document" else nc.number
    editor = browser(aud)
    address = url("examined-add", running.pk)
    fields = PostedControls(editor.get(address, headers=headers)).values
    revision = fresh(running).revision
    switch(admin, module, False)
    response = editor.post(
        address,
        {
            **fields,
            "kind": kind,
            "note": NOTE,
            "number": number,
            "reason": "Support the audit conclusions.",
        },
        headers=headers,
    )
    form = response.context["form"]
    notice = services.DOCUMENTS_OFF if kind == "document" else services.NC_OFF_EXAMINED
    assert list(form.errors["kind"]) == [notice]
    assert escape(notice) in response.text
    assert (
        'aria-describedby="id_kind_error"' in response.text
        and 'id="id_kind_error"' in response.text
    )
    again = PostedControls(response).values
    assert "kind" not in again and (again["number"], again["note"]) == (number, NOTE)
    switch(admin, module, True)
    unanswered = editor.post(address, again)
    assert unanswered.context["form"].has_error("kind", "required")
    assert fresh(running).revision == revision and not running.examined.exists()
    chosen = {**PostedControls(unanswered).values, "kind": kind}
    assert editor.post(address, chosen).status_code == 302
    assert services.examined_code(running.examined.get()) == number


@pytest.mark.parametrize("owner", ["audit", "nonconformance", "capa"])
def test_gone_remove_dialog_drops_its_notes_and_preview_but_keeps_the_typed_reason(
    running, sup, sup2, lis, nc, owner, monkeypatch
):
    reference = dict(
        system=lis,
        record_type="order",
        identifier="ROUND3-DISPATCH",
        display_label="Synthetic dispatch card",
    )
    if owner == "audit":
        parent = running
        row = go(
            services.link_examined_record,
            sup,
            parent,
            **reference,
            reason="Cite the external evidence.",
        )
        route = "internal_audits:examined-remove"
        service, name = services, "remove_examined"
    elif owner == "nonconformance":
        parent = nc
        row = nc_services.link_record(
            actor=sup,
            nc=nc,
            expected_revision=nc.revision,
            role="reviewed",
            **reference,
            reason="Track follow-up work.",
        )
        route = "nonconformance:record-unlink"
        service, name = nc_services, "unlink_record"
    else:
        capa = capa_services.raise_capa(
            actor=sup,
            title="Synthetic dispatch check",
            problem="Missed dispatch.",
            origin="audit",
            owner=sup,
        )
        parent, action = approved(capa, sup, sup2)
        row = capa_services.link_evidence_record(
            actor=sup,
            capa=parent,
            action=action,
            expected_revision=parent.revision,
            **reference,
            reason="Cite the source of the evidence.",
        )
        route = "nonconformance:capa-evidence-unlink"
        service, name = capa_services, "unlink_evidence_record"

    editor = browser(sup)
    address = reverse(route, args=[parent.pk, row.pk])
    page = editor.get(address, headers=DIALOG)
    assert page.status_code == 200 and reference["identifier"] in page.text
    assert page.context["notes"]
    refuse = Mock(side_effect=Http404("The linked record is gone."))
    monkeypatch.setattr(service, name, refuse)
    response = editor.post(address, {**PostedControls(page).values, "reason": NOTE}, headers=DIALOG)
    refuse.assert_called_once()
    assert response.status_code == 200 and response.context["form"].non_field_errors()
    assert response.context["cancel_url"] == page.context["cancel_url"]
    assert not response.context["notes"] and parent.number in response.text
    assert (
        reference["identifier"] not in response.text
        and reference["display_label"] not in response.text
    )
    assert PostedControls(response).values["reason"] == NOTE
    assert fresh(row).removed_at is None
