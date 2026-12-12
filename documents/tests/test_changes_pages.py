"""Change control from the register through a fresh signature and pinned evidence."""

from datetime import timedelta

import pytest
from django.urls import reverse

from attachments.inspection import inspect_bytes
from core import signing_policy
from core.models import LabModule, SignOff
from documents import services as documents
from documents.changes import selectors, services
from documents.changes.models import ChangeRecord, ChangeState
from documents.sample import text_pdf

from .conftest import PASSWORD, signed_submission
from .test_changes_services import approve, proposal, session
from .test_reviews import in_effect

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def url(name, *objects):
    return reverse(f"documents:changes:{name}", args=[obj.pk for obj in objects])


def lookup(name):
    return reverse("lookup", args=[f"change-{name}"])


@pytest.fixture
def training_on(db):
    return LabModule.objects.create(key="training", is_enabled=True)


@pytest.fixture
def guide(lead, team):
    return documents.create_document(
        actor=lead,
        number="DESK-204",
        title="Friday callback handover",
        doc_type="procedure",
        owner_team=team,
    )


def draft_data(approver, **extra):
    return proposal(approver.pk) | extra


def test_register_filters_and_sorts_latest_plans(client, lead, admin):
    client.force_login(lead)
    assert b"No changes yet" in client.get(url("list")).content
    change = services.create(actor=lead, **proposal(admin))
    other = services.create(
        actor=lead,
        **proposal(
            admin,
            title="Call rota",
            deviation=True,
            justification="Limited cover.",
            scope_limit="Mondays only.",
        ),
    )
    services.edit(
        actor=lead,
        change=change,
        expected_revision=1,
        reason="Specify the desk.",
        **proposal(admin, title="Reception handover"),
    )
    approve(other, admin)
    admin.first_name = "Morgan"
    admin.save(update_fields=["first_name"])

    def rows(**filters):
        response = client.get(url("list"), filters)
        assert response.status_code == 200
        return list(response.context["page_obj"])

    listed = rows(sort="title")
    assert listed == [other, change]
    assert [row.approver_name for row in listed] == ["admin", "Morgan"]
    assert rows(q="reception", kind="change", state="draft") == [change]
    assert not rows(q="Dispatch")
    assert rows(kind="deviation", sort="-approver") == [other]
    assert rows(q=other.number.lower(), state="approved") == [other]
    assert not rows(state="missing")


def test_manager_and_module_protect_every_page_and_lookup(
    client, admin, lead, tech, portal, module_on, training_on
):
    change = services.create(actor=admin, **proposal(lead))
    pages = [url("list"), url("create")] + [
        url(name, change) for name in ("detail", "edit", "withdraw", "approve", "close")
    ]
    lookups = [lookup(name) for name in ("approvers", "documents", "sessions")]
    for person in (tech, portal):
        client.force_login(person)
        for address in pages + lookups:
            assert client.get(address).status_code in (403, 404)
        for address in pages[1:]:
            assert client.post(address, draft_data(lead)).status_code in (403, 404, 405)
    client.force_login(lead)
    module_on.is_enabled = False
    module_on.save()
    for address in pages + lookups:
        assert client.get(address).status_code == 404
    assert client.post(url("create"), draft_data(lead)).status_code == 404
    assert ChangeRecord.objects.get().revision == 1


def test_scoped_lookups_and_submission_validate_choices(
    client, make_user, lead, admin, tech, guide, team
):
    client.force_login(lead)
    make_user("past", "supervisor", is_active=False)
    assert {r["text"] for r in client.get(lookup("approvers")).json()["results"]} == {
        "admin",
        "lead",
    }
    assert client.get(lookup("sessions")).status_code == 404
    for i in range(20):
        documents.create_document(
            actor=lead,
            number=f"DESK-X{i:02}",
            title="Coverage",
            doc_type="procedure",
            owner_team=team,
        )
    assert client.get(lookup("documents")).json()["more"]
    assert len(client.get(lookup("documents"), {"page": 2}).json()["results"]) == 1
    assert client.get(lookup("documents"), {"q": "desk callback"}).json()["results"] == [
        {"value": str(guide.pk), "text": f"{guide.number} · {guide.title}"}
    ]
    response = client.post(url("create"), draft_data(tech, documents=[guide.pk, guide.pk]))
    assert {"documents", "approver"} <= response.context["form"].errors.keys()
    response = client.post(url("create"), draft_data(admin, training_topics="Callback rota"))
    assert response.context["form"].errors
    assert not ChangeRecord.objects.exists()


def test_deviation_validates_and_draft_form_keeps_input_and_stale_corrections(
    client, lead, admin, guide, training_on
):
    client.force_login(lead)
    data = draft_data(
        admin,
        deviation="on",
        justification="Temporary change.",
        training_topics="Dispatch\r\n\r\n Reception ",
        documents=[guide.pk],
    )
    refused = client.post(url("create"), data)
    assert "scope_limit" in refused.context["form"].errors
    assert guide.title.encode() in refused.content
    data["scope_limit"] = "Friday only."
    response = client.post(url("create"), data)
    change = ChangeRecord.objects.get()
    assert response.url == url("detail", change)
    edit = url("edit", change)
    form = client.get(edit).context["form"]
    assert form["training_topics"].value() == "Dispatch\nReception"
    assert form["scope_limit"].value() == "Friday only."
    assert form["documents"].value() == [guide.pk]
    revised = data | {"expected_revision": 1, "title": "Friday change"}
    assert "reason" in client.post(edit, revised).context["form"].errors
    revised["reason"] = "Name the day."
    assert client.post(edit, revised).url == url("detail", change)
    stale = client.post(edit, revised | {"impact": "Keep this note."})
    assert stale.context["blocked"]
    assert b"Keep this note." in stale.content
    assert change.plans.count() == 2


def test_signing_shows_exact_facts_and_rechecks_history_before_credentials(
    client, lead, admin, guide
):
    change = services.create(actor=lead, **proposal(admin, documents=[guide]))
    address = url("approve", change)
    client.force_login(lead)
    assert address.encode() not in client.get(url("detail", change)).content
    assert client.get(address).status_code == 403
    assert client.post(address).status_code == 403
    client.force_login(admin)
    page = client.get(address)
    assert (
        guide.title.encode() in page.content and b"Changes since the last signature" in page.content
    )
    data = signed_submission(page, reason="The coverage is clear.")
    services.edit(
        actor=lead,
        change=change,
        expected_revision=1,
        reason="Change the day.",
        **proposal(admin, title="Friday desk", documents=[guide]),
    )
    stale = client.post(address, data)
    assert "history_boundary" in stale.context["form"].errors
    assert b"Change the day." in stale.content and b"Friday desk" in stale.content
    assert PASSWORD.encode() not in stale.content and b"The coverage is clear." in stale.content
    wrong = client.post(address, signed_submission(stale, "incorrect", reason="Reviewed again."))
    assert "confirm_password" in wrong.context["form"].errors
    assert not SignOff.objects.exists()
    saved = client.post(address, signed_submission(wrong, reason="Reviewed again."))
    assert saved.url == url("detail", change)
    change.refresh_from_db()
    assert change.approval.signed_by_id == admin.pk and change.approval.origin == "web"
    page = client.get(saved.url)
    assert change.approval.checksum.encode() in page.content
    assert url("edit", change).encode() not in page.content
    response = client.post(
        url("withdraw", change), {"reason": "Move cancelled.", "expected_revision": 3}
    )
    assert response.url == saved.url
    final = client.get(response.url)
    assert change.approval.checksum.encode() in final.content
    assert (
        b"Move cancelled." in final.content and url("close", change).encode() not in final.content
    )


def test_independence_and_lost_approval_access_explain_how_to_reassign(client, lead, admin):
    signing_policy.save_policy(
        actor=admin,
        expected_revision=0,
        reason="Use independent review.",
        new=signing_policy.values(signing_policy.policy())
        | {"independent_kinds": ["change_approval"]},
    )
    change = services.create(actor=lead, **proposal(lead))
    client.force_login(lead)
    detail = client.get(url("detail", change))
    assert b'id="approval-blocked"' in detail.content
    assert url("approve", change).encode() not in detail.content
    client.force_login(admin)
    lead.groups.clear()
    response = client.get(url("detail", change))
    assert b"approver no longer has access" in response.content
    assert url("edit", change).encode() in response.content


def test_closure_blocks_future_work_and_missing_versions(client, lead, admin, guide):
    client.force_login(admin)
    for fields in [
        {"effective_on": documents.laboratory_today() + timedelta(days=1)},
        {"documents": [guide]},
    ]:
        change = approve(services.create(actor=lead, **proposal(admin, **fields)), admin)
        page = client.get(url("detail", change))
        assert b'id="closure-blocked"' in page.content
        assert url("close", change).encode() not in page.content
        post = client.post(
            url("close", change), {"expected_revision": 2, "completion_note": "All done."}
        )
        assert post.context["blocked"]
        assert b"All done." in post.content
        change.refresh_from_db()
        assert change.state == ChangeState.APPROVED


def test_closure_checks_current_versions_and_hides_training_references_when_off(
    client, lead, admin, tech, director, guide, training_on
):
    pdf = inspect_bytes("desk.pdf", text_pdf(["Callback rota"]))
    version = in_effect(lead, director, guide, pdf)
    first = session(lead, tech)
    change = approve(
        services.create(
            actor=lead, **proposal(admin, documents=[guide], training_topics=["Handover"])
        ),
        admin,
    )
    need = selectors.current_plan(change).training.get()
    client.force_login(lead)
    address = url("close", change)
    form = client.get(address).context["form"]
    data = {field.name: field.value() for field in form.hidden_fields()}
    assert data[f"version_{guide.pk}"] == version.pk
    key = f"training_{need.pk}"
    data.update({key: first.pk, "completion_note": "Checked callbacks."})
    latest = session(lead, tech, first)
    rows = client.get(lookup("sessions"), {"q": "dispatch robin"}).json()["results"]
    assert [row["value"] for row in rows] == [str(latest.pk)]
    invalid = client.post(address, data)
    assert key in invalid.context["form"].errors
    data[key] = latest.pk
    stale = client.post(address, data | {f"version_{guide.pk}": version.pk + 1})
    assert stale.context["blocked"] and b"Checked callbacks." in stale.content
    training_on.is_enabled = False
    training_on.save()
    off = client.post(address, data)
    assert off.context["blocked"] and latest.trainer.encode() not in off.content
    training_on.is_enabled = True
    training_on.save()
    assert client.post(address, data).url == url("detail", change)
    need.refresh_from_db()
    assert need.evidence_id == latest.pk
    linked = reverse("training:detail", args=[latest.record_id]).encode()
    page = client.get(url("detail", change))
    assert linked in page.content and latest.trainer.encode() in page.content
    training_on.is_enabled = False
    training_on.save()
    off = client.get(url("detail", change))
    assert linked not in off.content and latest.trainer.encode() not in off.content
    assert b"Handover" in off.content


def test_draft_keeps_retired_document_until_explicitly_removed(client, lead, admin, guide):
    change = services.create(actor=lead, **proposal(admin, documents=[guide]))
    documents.retire_document(
        actor=lead,
        document=guide,
        expected_revision=guide.revision,
        reason="Replaced by a new rota.",
        retired_on=documents.laboratory_today(),
    )
    client.force_login(lead)
    edit = url("edit", change)
    assert f"{guide.title} · Retired".encode() in client.get(edit).content
    assert not client.get(lookup("documents")).json()["results"]
    data = draft_data(admin, title="New rota", expected_revision=1, reason="Update the rota.")
    refused = client.post(edit, data | {"documents": [guide.pk]})
    assert "documents" in refused.context["form"].errors
    assert client.post(edit, data).url == url("detail", change)
    assert not selectors.current_plan(change).documents.exists()


def test_reassigned_approver_keeps_typed_reason_without_signing_controls(client, lead, admin):
    change = services.create(actor=lead, **proposal(admin))
    client.force_login(admin)
    address = url("approve", change)
    data = signed_submission(client.get(address), reason="Checked the handover.")
    services.edit(
        actor=lead,
        change=change,
        expected_revision=1,
        reason="Stand in for approver.",
        **proposal(lead),
    )
    refused = client.post(address, data)
    assert refused.context["blocked"] and b"Checked the handover." in refused.content
    assert (
        b'name="confirm_password"' not in refused.content
        and PASSWORD.encode() not in refused.content
    )
    assert client.get(address).status_code == 403
    assert not SignOff.objects.exists()
