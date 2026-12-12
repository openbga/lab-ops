"""A software plan approval freezes only the facts that were shown, at one revision."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import VALIDATION_PLAN_CAPABILITY
from attachments import scan_job
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from clients.models import Client
from core import signoffs
from core.models import AuditEvent, LabModule, SigningPolicy, SignOff
from labeval import plans, register
from labeval.models import Requirement, ValidationEvidence, ValidationEvidenceBlob, ValidationPlan
from tests.signing_helpers import history_fields, signing_data

pytestmark = pytest.mark.django_db
PASSWORD = secrets.token_urlsafe(24)
FILE = inspect_bytes("layout.txt", b"One column")


def staff(name, role):
    person = User.objects.create_user(name, f"{name}@example.invalid", password=PASSWORD)
    person.groups.add(Group.objects.get_or_create(name=role)[0])
    return person


@pytest.fixture
def approver():
    user = staff("approver", "technical")
    user.user_permissions.add(Permission.objects.get(codename=VALIDATION_PLAN_CAPABILITY))
    return user


@pytest.fixture
def version():
    LabModule.objects.create(key="labeval", is_enabled=True)
    manager = staff("lead", "supervisor")
    owner = staff("operator", "technical")
    risk = register.add_risk_level(actor=manager, name="Manual check", rank=5)
    system = register.register_system(
        actor=manager,
        owner=owner,
        name="Collection calendar",
        label="2",
        supplier="Example",
        configuration="Daily summary",
        intended_use="Print a delivery schedule",
        risk_level=risk,
        risk_reason="A worker checks the dates.",
    )
    return system.versions.get()


def args(version, plan=None, actor=None):
    system = version.system
    system.refresh_from_db()
    keys = dict(
        actor=actor or system.owner, pk=system.pk, version_pk=version.pk, revision=system.revision
    )
    if plan:
        keys["plan_pk"] = plan.pk
    return keys


@pytest.fixture
def draft(version):
    return plans.start_plan(
        **args(version), approach="Check date boundaries", reason="Plan checks at week boundaries."
    )


def add(plan, **changes):
    values = dict(
        description="Include Monday",
        method="test",
        risk_level=plan.version.risk_level,
        reason="Monday schedules are part of intended use.",
    )
    return plans.add_requirement(**args(plan.version, plan), **(values | changes))


def signature(plan, user):
    return dict(
        **args(plan.version, plan, user),
        password_hash=user.password,
        shown=plans.signing_key(user, plan),
        reason="The plan accounts for the required calendar dates.",
    )


def url(name, plan, *ids):
    return reverse("labeval:" + name, args=[plan.version.system_id, plan.version_id, plan.pk, *ids])


def test_requirement_methods_need_the_right_support(draft):
    for invalid in (
        {"description": " "},
        {"risk_level": None},
        {"method": "missing"},
        {"method": "supplier", "rationale": "As delivered"},
        {"method": "earlier", "evidence": FILE},
        {
            "method": "supplier",
            "rationale": "As delivered",
            "evidence": replace(FILE, data=b"<html>"),
        },
        {"method": "no_test", "rationale": " "},
        {"method": "no_test", "rationale": "No need", "evidence": FILE},
        {"method": "test", "evidence": FILE},
    ):
        with pytest.raises(ValidationError):
            add(draft, **invalid)
    assert not draft.requirements.exists()
    assert not ValidationEvidence.objects.exists()
    add(draft)
    add(draft, method="supplier", rationale="Standard layout", evidence=FILE)
    add(draft, method="earlier", rationale="Layout unchanged", evidence=FILE)
    add(draft, method="no_test", rationale="Cosmetic")
    assert draft.requirements.count() == 4
    assert AuditEvent.objects.filter(action="labeval.requirement_added").count() == 4


def test_approval_requires_authority_current_facts_and_fresh_password(draft, approver):
    with pytest.raises(ValidationError, match="at least one"):
        plans.approve_plan(**signature(draft, approver))
    before = signature(draft, approver)
    add(draft)
    with pytest.raises(ValidationError, match="changed"):
        plans.approve_plan(**before)
    current = signature(draft, approver)
    for change in (
        {"password_hash": None},
        {"password_hash": "outdated"},
        {"shown": before["shown"]},
        {"shown": ""},
    ):
        with pytest.raises(ValidationError):
            plans.approve_plan(**(current | change))
    with pytest.raises(PermissionDenied):
        plans.approve_plan(**signature(draft, draft.version.created_by))
    approver.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        plans.approve_plan(**current)
    assert not SignOff.objects.exists()


def test_approver_sees_and_signs_the_exact_record(client, draft, approver):
    req = add(draft, method="supplier", rationale="Standard layout", evidence=FILE)
    page = url("plan-approve", draft)
    client.force_login(approver)
    form = client.get(page)
    for fact in (
        FILE.sha256,
        req.description,
        req.rationale,
        draft.approach,
        draft.version.configuration,
    ):
        assert fact.encode() in form.content
    fields = form.context["form"].initial | history_fields(
        approver, "eval", draft.version.system_id
    )
    bad = client.post(page, fields | signing_data(approver, secrets.token_urlsafe(18)))
    assert "confirm_password" in bad.context["form"].errors
    assert not SignOff.objects.exists()
    changed = client.post(
        page, fields | signing_data(approver, PASSWORD) | {"history_boundary": "0" * 64}
    )
    assert "history_boundary" in changed.context["form"].errors
    assert not SignOff.objects.exists()
    user = approver
    user.first_name = "Updated"
    user.save(update_fields=["first_name"])
    stale = client.post(page, fields | signing_data(approver, PASSWORD))
    assert plans.PLAN_CHANGED.encode() in stale.content
    assert PASSWORD.encode() not in stale.content
    assert not SignOff.objects.exists()
    fields = client.get(page).context["form"].initial | history_fields(
        approver, "eval", draft.version.system_id
    )
    result = client.post(page, fields | signing_data(approver, PASSWORD))
    assert result.url == url("plan-detail", draft)
    signed = plans.require_approved_plan(draft.version)
    signature_row = signed.sign_off
    assert signature_row.version == 2 and signature_row.kind == "eval_plan"
    assert signature_row.origin == "web" and signature_row.factors == ["username", "password"]
    assert signature_row.record_revision == fields["expected_revision"]
    assert signature_row.signer_name == "Updated"
    assert signature_row.signed_by == approver
    assert signoffs.intact(signature_row)
    assert signoffs.signed(signature_row)["record"] == plans.plan_facts(signed)
    assert FILE.sha256 in signature_row.content and FILE.name not in signature_row.content
    assert (
        AuditEvent.objects.get(action="labeval.plan_approved").after["checksum"]
        == signature_row.checksum
    )
    signature_row.checksum = "bad"
    assert not plans.approval_holds(signed)


def test_an_unrelated_signature_cannot_freeze_a_draft(draft, approver):
    add(draft)
    other = signoffs.sign(
        signer=approver,
        meaning=SignOff.Meaning.APPROVED,
        record_type="other.record",
        record_id=draft.pk,
        facts={"number": draft.number},
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        ValidationPlan.objects.filter(pk=draft.pk).update(sign_off=other)
    assert not plans.approved_plan(draft.version)


def test_signed_requirements_and_uploads_are_permanent(draft, approver):
    item = add(draft, method="earlier", rationale="Same options", evidence=FILE)
    signed = plans.approve_plan(**signature(draft, approver))
    with pytest.raises(ValidationError):
        add(signed)
    with pytest.raises(ValidationError):
        plans.remove_requirement(
            **args(draft.version, signed), requirement_pk=item.pk, reason="Oops"
        )
    for write in (
        lambda: ValidationPlan.objects.filter(pk=signed.pk).update(sign_off=None),
        lambda: ValidationPlan.objects.filter(pk=signed.pk).update(approach="new"),
        lambda: signed.requirements.update(description="replaced"),
        lambda: signed.requirements.all().delete(),
        lambda: Requirement.objects.create(
            plan=signed, description="new", method="test", risk_level=draft.version.risk_level
        ),
        lambda: ValidationEvidence.objects.update(original_name="new.txt"),
        lambda: ValidationEvidenceBlob.objects.update(data=b"changed"),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            write()
    assert plans.approval_holds(plans.latest_plan(signed.version))


def test_new_revision_keeps_previous_evidence_and_requires_a_new_approval(draft, approver):
    item = add(draft, method="earlier", rationale="Same options", evidence=FILE)
    signed = plans.approve_plan(**signature(draft, approver))
    version = signed.version
    with pytest.raises(ValidationError):
        plans.start_plan(**args(version), reason=" ")
    second = plans.start_plan(**args(version), reason="Confirm a new layout")
    new_item = second.requirements.get()
    assert second.number == 2 and second.source == signed and new_item.source == item
    assert new_item.evidence_id == item.evidence_id
    assert not plans.approved_plan(version)
    edited = plans.edit_requirement(
        **args(version, second),
        requirement_pk=new_item.pk,
        description="Confirm new column",
        method="test",
        risk_level=item.risk_level,
        reason="New format",
    )
    assert edited.evidence is None
    assert plans.approval_holds(plans.plans_for(version).get(pk=signed.pk))
    assert ValidationEvidence.objects.count() == 1
    assert plans.approve_plan(**signature(second, approver)).sign_off_id != signed.sign_off_id
    assert SignOff.objects.count() == 2


def test_held_requirement_blocks_file_and_plan_approval(
    client, draft, approver, settings, monkeypatch
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    item = add(draft, method="supplier", rationale="Standard layout", evidence=FILE)
    assert ScanRequest.objects.filter(
        source="labeval.validationevidence", object_id=item.evidence_id
    ).exists()
    read = url("requirement-evidence", draft, item.pk)
    client.force_login(approver)
    for page in ("plan-detail", "plan-approve"):
        response = client.get(url(page, draft))
        assert b"Awaiting scan" in response.content and read.encode() not in response.content
    assert client.get(read).status_code == 403
    with pytest.raises(ValidationError, match="Awaiting scan"):
        plans.approve_plan(**signature(draft, approver))
    assert not SignOff.objects.exists()
    monkeypatch.setattr("attachments.clamd.scan", lambda data: True)
    scan_job.run(timezone.now())
    assert client.get(read).content == FILE.data
    assert plans.approve_plan(**signature(draft, approver)).is_approved


def test_authorized_evidence_only_and_module_switch(client, draft, approver):
    item = add(draft, method="earlier", rationale="Same options", evidence=FILE)
    read = url("requirement-evidence", draft, item.pk)
    client.force_login(approver)
    download = client.get(read)
    assert download.content == FILE.data
    assert (
        "evidence-" in download["Content-Disposition"]
        and FILE.name not in download["Content-Disposition"]
    )
    assert (
        "no-store" in download["Cache-Control"] and "sandbox" in download["Content-Security-Policy"]
    )
    assert client.get(url("requirement-add", draft)).status_code == 403
    assert (
        client.get(
            reverse(
                "labeval:requirement-evidence", args=[draft.version.system_id, 0, draft.pk, item.pk]
            )
        ).status_code
        == 404
    )
    portal = User.objects.create_user(
        "portal", client=Client.objects.create(name="Sample", account_number="S1")
    )
    client.force_login(portal)
    assert client.get(read).status_code == 403
    client.force_login(approver)
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    assert client.get(read).status_code == 404
    assert client.get(url("plan-detail", draft)).status_code == 404
    with pytest.raises(Http404):
        add(draft)
    assert item.evidence.blob.data == FILE.data


def test_edit_and_remove_from_draft_keep_a_reason_and_history(client, draft):
    owner = draft.version.system.owner
    client.force_login(owner)
    item = add(draft)
    edit = url("requirement-edit", draft, item.pk)
    revision = args(draft.version)["revision"]
    post = dict(
        revision=revision,
        description="One column",
        method="supplier",
        risk_level=item.risk_level_id,
        rationale="Same layout",
        reason="Changed schedule",
    )
    assert b"Attach the evidence" in client.post(edit, post).content
    assert (
        client.post(
            edit, {**post, "evidence": SimpleUploadedFile(FILE.name, FILE.data)}
        ).status_code
        == 302
    )
    item.refresh_from_db()
    assert item.evidence.sha256 == FILE.sha256
    response = client.post(edit, {**post, "revision": revision + 1, "description": "Two columns"})
    assert response.status_code == 302
    item.refresh_from_db()
    assert item.evidence.sha256 == FILE.sha256
    remove = url("requirement-remove", draft, item.pk)
    assert client.post(remove, {"revision": revision + 2, "reason": ""}).status_code == 200
    assert (
        client.post(
            remove, {"revision": revision + 2, "reason": "Layout no longer used."}
        ).status_code
        == 302
    )
    detail = client.get(url("plan-detail", draft))
    assert b"Layout no longer used." in detail.content and b"Two columns" in detail.content
    stale = client.post(edit, {**post, "description": "Three columns"})
    assert b"This requirement has been removed" in stale.content
    assert b"Three columns" in stale.content and b"Changed schedule" in stale.content
    assert client.get(edit).status_code == 404
    assert client.post(url("requirement-edit", draft, 0), post).status_code == 404
    assert not draft.requirements.exists()
    assert ValidationEvidence.objects.count() == 1


def test_failed_audit_rolls_back_upload_and_signature(draft, approver, monkeypatch):
    add(draft)

    def fail(*args, **kwargs):
        raise RuntimeError

    monkeypatch.setattr(plans, "event", fail)
    with pytest.raises(RuntimeError):
        add(draft, method="supplier", rationale="Standard", evidence=FILE)
    with pytest.raises(RuntimeError):
        plans.approve_plan(**signature(draft, approver))
    assert not ValidationEvidence.objects.exists()
    assert draft.requirements.count() == 1
    assert not SignOff.objects.exists()
    assert not plans.approved_plan(draft.version)


@pytest.mark.django_db(transaction=True)
def test_concurrent_requirement_and_approval_cannot_both_commit(draft, approver):
    add(draft)
    approval = signature(draft, approver)
    edit = args(draft.version, draft)
    gate = Barrier(2)

    def work(service, kwargs):
        try:
            gate.wait(timeout=15)
            return service(**kwargs)
        except ValidationError:
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        signing = pool.submit(work, plans.approve_plan, approval)
        changing = pool.submit(
            work,
            plans.add_requirement,
            dict(
                **edit,
                description="Include Tuesday",
                reason="Check a second date before approval.",
                method="test",
                risk_level=draft.version.risk_level,
            ),
        )
        assert bool(signing.result(timeout=25)) != bool(changing.result(timeout=25))
    assert (SignOff.objects.count(), draft.requirements.count()) in {(1, 1), (0, 2)}


def test_stale_approach_and_withdrawn_version_do_not_accept_more_work(client, draft, approver):
    version = draft.version
    client.force_login(version.system.owner)
    form = url("plan-edit", draft)
    old = client.get(form).context["form"].initial
    assert old["approach"] == draft.approach
    add(draft)
    posted = {"approach": "Check the whole week", "reason": "New cutoff"}
    stale = client.post(form, {**old, **posted})
    assert b"Check the whole week" in stale.content and b"system changed" in stale.content
    good = client.post(form, {"revision": args(version)["revision"], **posted})
    assert good.url == url("plan-detail", draft)
    draft.refresh_from_db()
    assert draft.approach == posted["approach"]
    assert AuditEvent.objects.get(action="labeval.plan_edited").reason == posted["reason"]
    register.withdraw_version(**args(version), reason="New proposed version")
    with pytest.raises(ValidationError, match="under validation"):
        add(draft)
    with pytest.raises(ValidationError, match="under validation"):
        plans.approve_plan(**signature(draft, approver))
    assert not SignOff.objects.exists()
    client.force_login(approver)
    response = client.get(url("plan-approve", draft))
    assert b'name="confirm_password"' not in response.content
    assert b"Check the whole week" in response.content


def test_independent_plan_approval_checks_requirement_editors(draft, approver):
    system = draft.version.system
    item = add(draft)
    approver.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    plans.edit_requirement(
        **args(draft.version, draft, approver),
        requirement_pk=item.pk,
        description="Include Tuesday",
        risk_level=item.risk_level,
        method=item.method,
        reason="Check both days",
    )
    SigningPolicy.objects.create(pk=1, independent_kinds=["eval_plan"])
    with pytest.raises(ValidationError, match="did not work"):
        plans.approve_plan(**signature(draft, approver))
    assert not system.versions.get().plans.get().is_approved
