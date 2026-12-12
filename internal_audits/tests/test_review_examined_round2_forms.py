"""What the editing page renders when a module or a referenced record disappears."""

from unittest.mock import Mock

import pytest
from django.http import Http404
from django.urls import reverse

from core.models import AuditEvent, LabModule
from internal_audits import services
from internal_audits.models import ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import nc as nc
from internal_audits.tests.test_pages import classes as classes
from internal_audits.tests.test_pages import form_inputs, main, record, url
from internal_audits.tests.test_review_audits_round1_forms import browser
from nonconformance import services as nc_services
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize(
    ("kind", "module", "notice"),
    [
        ("quality", "nonconformance", services.NC_OFF_EXAMINED),
        ("document", "documents", services.DOCUMENTS_OFF),
    ],
)
def test_disabled_kind_explains_the_switch_and_keeps_the_edit(
    running, aud, sup, docs_on, kind, module, notice, stale
):
    editor = browser(aud)
    address = url("examined-add", running.pk)
    fields = form_inputs(editor.get(address))
    if stale:
        go(
            services.add_questions,
            sup,
            running,
            questions="Which log was checked?",
            reason="Cover the planned checks.",
        )
    LabModule.objects.filter(key=module).update(is_enabled=False)
    count = AuditEvent.objects.count()
    typed = {"number": "EXAMPLE-22", "note": "Compared the signed page."}
    response = editor.post(address, {**fields, **typed, "kind": kind})
    form = response.context["form"]
    assert typed.items() <= PostedControls(response).values.items()
    assert (services.STALE in form.non_field_errors()) == stale
    assert not ExaminedRecord.objects.exists() and AuditEvent.objects.count() == count
    assert list(form.errors["kind"]) == [notice]


@pytest.mark.parametrize("change", ["only-ticket", "other-kind-offered", "audit-changed"])
def test_restored_document_number_requires_a_new_choice(
    running, aud, sup, make_ticket, make_document, change
):
    ticket = make_ticket()
    document = make_document(number=ticket.number, effective=False)
    editor = browser(aud)
    address = url("examined-add", running.pk)
    typed = {"kind": "document", "number": document.number, "note": "Read the procedure."}
    keep_page(editor, aud, editor.get(address), typed)
    off = ["documents"] if change == "other-kind-offered" else ["documents", "nonconformance"]
    LabModule.objects.filter(key__in=off).update(is_enabled=False)
    if change == "audit-changed":
        go(
            services.add_questions,
            sup,
            running,
            questions="Has the procedure changed?",
            reason="Cover the planned checks.",
        )

    restored = editor.get(address)
    assert restored.context["kept"]["restored"] and restored.context["kept"]["missed"]
    controls = PostedControls(restored).values
    assert (controls["number"], controls["note"]) == (document.number, typed["note"])
    response = editor.post(address, controls)
    rows = list(ExaminedRecord.objects.values_list("kind", "request__number", "note"))
    assert rows == [], f"Saving the restored document entry recorded {rows}"
    assert response.status_code == 200
    form = response.context["form"]
    if change == "audit-changed":
        assert services.STALE in form.non_field_errors()
    else:
        assert form.has_error("kind")


@pytest.mark.parametrize(
    ("route", "service", "typed"),
    [
        ("question-edit", "update_question", {"text": "New wording", "reference": "Annex B"}),
        ("question-remove", "remove_question", {}),
        ("question-answer", "answer_question", {"answer": "conforming", "note": "Signed log"}),
    ],
)
def test_gone_question_retains_the_parent_and_the_posted_fields(
    running, sup, monkeypatch, route, service, typed
):
    original = "Was the synthetic receipt register countersigned?"
    (question,) = go(
        services.add_questions, sup, running, questions=original, reason="Cover the planned checks."
    )
    editor = browser(sup)
    address = url(route, running.pk, question.pk)
    page = editor.get(address)
    refused = Mock(side_effect=Http404("Question no longer present"))
    monkeypatch.setattr(services, service, refused)
    response = editor.post(address, {**form_inputs(page), **typed})
    refused.assert_called_once()
    assert response.status_code == 200 and response.context["form"].non_field_errors()
    assert response.context["audit"].pk == running.pk
    assert response.context["cancel_url"] == url("detail", running.pk) + "#checklist-heading"
    assert response.context["crumbs"][:2] == page.context["crumbs"][:2]
    assert typed.items() <= PostedControls(response).values.items()
    assert original not in main(response), "The gone form repeats the stored question"


def test_gone_finding_link_keeps_the_finding_without_naming_the_missing_record(
    running, sup, classes, nc, monkeypatch
):
    finding = record(
        running, sup, finding_class="Major nonconformity", respond_by=services.laboratory_today()
    )
    link = go(
        services.link_record,
        sup,
        running,
        finding=finding,
        number=nc.number,
        reason="Track follow-up work.",
    )
    address = url("finding-unlink", running.pk, finding.pk, link.pk)
    editor = browser(sup)
    page = editor.get(address)
    assert nc.number in main(page)
    refused = Mock(side_effect=Http404("Link no longer present"))
    monkeypatch.setattr(services, "unlink_record", refused)
    response = editor.post(address, {**form_inputs(page), "reason": "Recorded on another line."})
    refused.assert_called_once()
    assert response.context["form"].non_field_errors()
    assert (
        response.context["cancel_url"] == url("detail", running.pk) + f"#finding-{finding.number}"
    )
    assert response.context["audit"].pk == running.pk
    assert "Recorded on another line." in main(response)
    assert nc.number not in main(response), response.context["page_title"]


@pytest.mark.parametrize(
    ("route", "method", "preview"),
    [
        ("ticket-unlink", "unlink_ticket", "link"),
        ("record-unlink", "unlink_record", "external"),
        ("relation-remove", "remove_relation", "relation"),
    ],
)
def test_nonconformance_gone_forms_keep_the_same_parent_and_omit_the_preview(
    modules_on, nc, sup, lis, make_ticket, monkeypatch, route, method, preview
):
    parent = nc
    args = {"nc": parent, "actor": sup, "expected_revision": parent.revision}
    if route == "ticket-unlink":
        linked = nc_services.link_ticket(
            **args, request=make_ticket(), reason="Record the supporting ticket."
        )
    elif route == "record-unlink":
        linked = nc_services.link_record(
            **args,
            system=lis,
            record_type="order",
            identifier="ORDER-TEST-22",
            role="reviewed",
            reason="Track follow-up work.",
        )
    else:
        other = nc_services.raise_nonconformance(
            actor=sup,
            title="Synthetic delay",
            description="Late record",
            source="equipment",
            severity="minor",
        )
        linked = nc_services.add_relation(
            **args, other=other, relation="related", reason="Record the supporting investigation."
        )
    editor = browser(sup)
    address = reverse(f"nonconformance:{route}", args=[parent.pk, linked.pk])
    page = editor.get(address)
    assert page.context[preview].pk == linked.pk
    refused = Mock(side_effect=Http404("Link no longer present"))
    monkeypatch.setattr(nc_services, method, refused)
    response = editor.post(address, {**form_inputs(page), "reason": "Reviewed twice."})
    refused.assert_called_once()
    assert response.context["nc"].pk == parent.pk
    assert response.context["cancel_url"] == reverse("nonconformance:detail", args=[parent.pk])
    assert response.context["crumbs"] == page.context["crumbs"]
    assert preview not in response.context and response.context["form"].non_field_errors()
    assert PostedControls(response).values["reason"] == "Reviewed twice."
    assert fresh(linked).removed_at is None
