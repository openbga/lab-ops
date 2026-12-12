"""Independent regression checks for the controlled documents candidate, using synthetic data."""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from datetime import UTC, datetime, timedelta
from html import unescape
from io import StringIO
from pathlib import Path
from threading import Barrier, Event
from time import monotonic, sleep
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from accounts.models import CapabilityEnd, User
from accounts.roles import ROLES
from attachments.inspection import inspect_bytes
from core import lab_profile, modules, signoffs
from core import signing as signing_service
from core.models import Announcement, AuditEvent, Lab, LabContact, LabModule, SignOff
from documents import services, views
from documents.models import APPROVER_CAPABILITIES, Document, Version, VersionFile, VersionState
from documents.seed import APPROVER_CAPABILITIES as DEMO_APPROVER_CAPABILITIES
from documents.tests import conftest as document_fixtures
from documents.tests import test_flow as flow_examples
from documents.tests import test_pages as page_examples
from documents.tests.conftest import signed_submission
from jobs.actor import system_account
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory
from teams.models import Team

# Keep the document app's fixtures local to this review module.
PASSWORD = document_fixtures.PASSWORD
grant = document_fixtures.grant
admin = document_fixtures.admin
director = document_fixtures.director
lead = document_fixtures.lead
make_user = document_fixtures.make_user
module_on = document_fixtures.module_on
pdf = document_fixtures.pdf
plain_static_storage = document_fixtures.plain_static_storage
policy_approver = document_fixtures.policy_approver
portal = document_fixtures.portal
quick_password_hasher = document_fixtures.quick_password_hasher
team = document_fixtures.team
tech = document_fixtures.tech


def review_session(user):
    session = Client()
    if user is not None:
        session.force_login(user)
    return session


def document_url(action, document=None, version=None):
    args = [item.pk for item in (document, version) if item is not None]
    return reverse(f"documents:{action}", args=args)


def form_revision(response):
    assert response.status_code == 200
    form = response.context["form"]
    control = str(form["expected_revision"])
    assert control.encode() in response.content
    return int(form["expected_revision"].value())


def revision_of(document):
    return Document.objects.values_list("revision", flat=True).get(pk=document.pk)


@pytest.fixture
def at_stage(module_on, lead, team, pdf):
    """Reach the named state through normal, authorized changes."""

    def build(stage, *, kind="procedure", upload=None, signer=None):
        document = services.create_document(
            actor=lead,
            number=f"DOC-{Document.objects.count() + 1}",
            title="Sample inventory",
            doc_type=kind,
            owner_team=team,
        )
        if stage == "empty":
            return document, None
        version = services.add_version(
            actor=lead,
            document=document,
            label="2.1",
            change_summary="First issue.",
            upload=upload or pdf,
            expected_revision=revision_of(document),
        )
        if stage == "withdrawn":
            services.withdraw_version(
                actor=lead,
                document=document,
                version_id=version.pk,
                reason="Replace drawing.",
                expected_revision=revision_of(document),
            )
        elif stage != "draft":
            services.submit_version(
                actor=lead,
                document=document,
                version_id=version.pk,
                expected_revision=revision_of(document),
                reason="The draft is ready for approval.",
            )
            if stage != "in_review":
                services.approve_version(
                    actor=signer,
                    document=document,
                    version_id=version.pk,
                    expected_revision=revision_of(document),
                    reason="Checked the draft and its file.",
                )
                if stage != "approved":
                    day = timezone.localdate() + timedelta(days=int(stage == "scheduled"))
                    services.schedule_version(
                        actor=lead,
                        document=document,
                        version_id=version.pk,
                        effective_from=day,
                        expected_revision=revision_of(document),
                        reason="Release the approved document for use.",
                    )
                    if stage == "retired":
                        services.retire_document(
                            actor=lead,
                            document=document,
                            retired_on=day,
                            reason="Replaced.",
                            expected_revision=revision_of(document),
                        )
        document.refresh_from_db()
        version.refresh_from_db()
        assert version.status(timezone.localdate()) == stage
        return document, version

    return build


@pytest.fixture
def account_for_review(make_user, portal):
    def make(audience, kind="procedure"):
        if audience == "anonymous":
            return None
        if audience == "scheduled_jobs":
            return system_account()
        if audience in ROLES:
            return make_user(f"review-{audience}", audience)
        if audience == "portal":
            return portal
        if audience == "inactive":
            return make_user("inactive-reviewer", "technical", is_active=False)
        role = () if audience == "grant_without_role" else ("technical",)
        actor = portal if audience == "portal_with_grant" else make_user("sample-reader", *role)
        capability = APPROVER_CAPABILITIES[kind]
        if audience == "other_type":
            capability = next(v for v in APPROVER_CAPABILITIES.values() if v != capability)
        if audience == "group_grant":
            group = Group.objects.create(name="Document review group")
            group.permissions.add(
                Permission.objects.get(
                    content_type__app_label="accounts",
                    codename=capability,
                )
            )
            actor.groups.add(group)
        else:
            actor = grant(actor, capability)
        if audience == "ended_grant":
            CapabilityEnd.objects.create(
                user=actor,
                permission=actor.user_permissions.get(codename=capability),
                ends_at=timezone.now() - timedelta(days=2),
            )
        return actor

    return make


@pytest.fixture
def route_states(at_stage, director):
    empty, _ = at_stage("empty")
    draft, draft_version = at_stage("draft")
    review, review_version = at_stage("in_review")
    approved, approved_version = at_stage("approved", signer=director)
    return {
        "list": document_url("list"),
        "detail": document_url("detail", review),
        "create": document_url("create"),
        "edit": document_url("edit", empty),
        "retire": document_url("retire", empty),
        "version-add": document_url("version-add", empty),
        "version-submit": document_url("version-submit", draft, draft_version),
        "version-approve": document_url("version-approve", review, review_version),
        "version-return": document_url("version-return", review, review_version),
        "version-withdraw": document_url("version-withdraw", review, review_version),
        "version-schedule": document_url("version-schedule", approved, approved_version),
        "version-file": document_url("version-file", review, review_version),
        "profile": reverse("lab-profile", args=[INITIAL_LABORATORY_ID]),
        "director": reverse("lab-contact-edit", args=[INITIAL_LABORATORY_ID, "director"]),
        "security": reverse("security-settings"),
    }


AUDIENCES = (
    "anonymous",
    *ROLES,
    "direct_grant",
    "group_grant",
    "ended_grant",
    "other_type",
    "grant_without_role",
    "inactive",
    "portal",
    "portal_with_grant",
    "scheduled_jobs",
)


def expected_route_status(audience, route, method):
    if audience in ("anonymous", "scheduled_jobs", "inactive"):
        return 302
    if route == "version-file" and method != "get":
        return 405
    if audience in ("grant_without_role", "portal", "portal_with_grant"):
        return 403
    manages = audience in ("admin", "supervisor")
    approves = audience in ("direct_grant", "group_grant")
    if route in ("profile", "detail", "list"):
        return 200
    if route in ("director", "security"):
        return 200 if audience == "admin" else 403
    if route in ("create", "edit", "retire", "version-add"):
        return 200 if manages else 403
    if not (manages or approves):
        return 404
    if route == "version-withdraw" and not manages:
        return 403
    if route in ("version-approve", "version-return") and not approves:
        return 403
    if route in ("version-submit", "version-schedule") and not manages:
        return 403
    return 200


@pytest.mark.parametrize("audience", AUDIENCES)
def test_route_audiences_and_methods(route_states, account_for_review, audience):
    Lab.objects.get_or_create(pk=1, defaults={"name": "Example laboratory"})
    contact = LabContact.objects.create(kind="director", name="Example Profile Director")
    session = review_session(account_for_review(audience))
    for route, address in route_states.items():
        for method in ("get", "head", "post"):
            response = getattr(session, method)(address)
            expected = expected_route_status(audience, route, method)
            assert response.status_code == expected, (audience, route, method)
            if method == "get" and expected == 200 and route == "detail":
                reads_review = audience in ("supervisor", "admin", "direct_grant", "group_grant")
                body = response.content
                assert (b'id="versions-heading"' in body) == reads_review
                assert (b'id="history-heading"' in body) == reads_review
                assert (f'href="{route_states["version-file"]}"'.encode() in body) == reads_review
            if method == "get" and expected == 200 and route in ("profile", "security"):
                assert (contact.name.encode() in response.content) == (route == "profile")
            if expected == 302:
                assert response.url.split("?")[0] == reverse("account_login")


@pytest.mark.parametrize("audience", ["anonymous", "supervisor", "portal_with_grant"])
def test_module_off_hides_every_document_route(route_states, account_for_review, audience):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    session = review_session(account_for_review(audience))
    for name, address in route_states.items():
        if name in ("profile", "director", "security"):
            continue
        for method in ("get", "head", "post"):
            assert getattr(session, method)(address).status_code == 404, (name, method)


@pytest.mark.parametrize("kind", list(APPROVER_CAPABILITIES))
@pytest.mark.parametrize(
    "audience,allowed",
    [
        ("direct_grant", True),
        ("group_grant", True),
        ("ended_grant", False),
        ("other_type", False),
        ("grant_without_role", False),
        ("portal_with_grant", False),
    ],
)
def test_each_document_approval_grant(at_stage, account_for_review, kind, audience, allowed):
    document, version = at_stage("in_review", kind=kind)
    actor = account_for_review(audience, kind)
    session = review_session(actor)
    address = document_url("version-approve", document, version)
    if allowed:
        assert session.post(
            address,
            signed_submission(
                session.get(address), reason="Reviewed the document and its current version."
            ),
        ).url == (document_url("detail", document))
        version.refresh_from_db()
        assert version.state == "approved" and version.approval.signed_by_id == actor.pk
    else:
        assert session.get(address).status_code in (403, 404)
        assert session.post(
            address,
            {
                "expected_revision": document.revision,
                "confirm_password": PASSWORD,
            },
        ).status_code in (403, 404)
        assert not SignOff.objects.exists()


@pytest.mark.parametrize(
    "audience",
    [
        "client_services",
        "account_manager",
        "technical",
        "supervisor",
        "admin",
        "direct_grant",
        "group_grant",
        "other_type",
        "ended_grant",
    ],
)
def test_download_access_in_each_lifecycle_state(at_stage, account_for_review, director, audience):
    session = review_session(account_for_review(audience))
    for stage in (
        "draft",
        "in_review",
        "approved",
        "scheduled",
        "effective",
        "withdrawn",
        "retired",
    ):
        document, version = at_stage(stage, signer=director)
        allowed = stage == "effective" or audience in (
            "supervisor",
            "admin",
            "direct_grant",
            "group_grant",
        )
        response = session.get(document_url("version-file", document, version))
        assert response.status_code == (200 if allowed else 404), (stage, audience)
        if allowed:
            assert bytes(response.content) == bytes(version.file.data)


def test_approval_displays_exact_file_facts_kept_in_signature(at_stage, director):
    upload = inspect_bytes("inventory.txt", b"Sample inventory\n" * 139)
    document, version = at_stage("in_review", upload=upload)
    session = review_session(director)
    address = document_url("version-approve", document, version)
    form = session.get(address)
    section = (
        form.content.decode().split("<legend>What you sign</legend>")[1].split("</fieldset>")[0]
    )
    visible = " ".join(unescape(strip_tags(section)).split())
    response = session.post(
        address, signed_submission(form, reason="Reviewed the document and its current version.")
    )
    assert response.status_code == 302
    version.refresh_from_db()
    file_facts = signoffs.signed(version.approval)["record"]["version"]["file"]
    assert file_facts["sha256"] in visible
    # Grouped and ungrouped exact byte counts are both readable.
    size = str(file_facts["size"])
    missing = []
    # Adapted (coordinator): strip_tags joins a fact's label and value ("File size2363 bytes"),
    # so the number is matched between non-digits rather than word boundaries.
    if not re.search(rf"(?<!\d){size}(?!\d)", re.sub(r"(?<=\d)[, ](?=\d{{3}}\b)", "", visible)):
        missing.append(f"{size} bytes")
    if file_facts["content_type"] not in visible:
        missing.append(file_facts["content_type"])
    assert not missing, f"Signed values absent from What you sign: {missing}"


@pytest.mark.parametrize("change", ["title", "approval", "withdrawal"])
def test_superseded_approval_is_refused_before_password_check(
    at_stage,
    director,
    make_user,
    lead,
    team,
    change,
    monkeypatch,
):
    document, version = at_stage("in_review")
    signer = review_session(director)
    address = document_url("version-approve", document, version)
    shown = signed_submission(
        signer.get(address), reason="Reviewed the document and its current version."
    )
    if change == "approval":
        second = review_session(
            grant(make_user("second-signer", "technical"), "approve_procedures")
        )
        assert (
            second.post(
                address,
                signed_submission(
                    second.get(address), reason="Reviewed the document and its current version."
                ),
            ).status_code
            == 302
        )
    else:
        manager = review_session(lead)
        target = (
            document_url("edit", document)
            if change == "title"
            else document_url("version-withdraw", document, version)
        )
        values = (
            {
                "title": "Updated inventory",
                "owner_team": team.pk,
                "reason": "Clarify the inventory title.",
            }
            if change == "title"
            else {"reason": "Needs revision."}
        )
        assert (
            manager.post(
                target,
                {
                    **values,
                    "expected_revision": form_revision(manager.get(target)),
                },
            ).status_code
            == 302
        )
    # Observe the actual checker, preserving its normal return value and side effects.

    check = Mock(wraps=signing_service.check_factors)
    monkeypatch.setattr(signing_service, "check_factors", check)
    before = SignOff.objects.count()
    refused = signer.post(address, shown)
    assert refused.status_code == 200 and b"changed after you opened" in refused.content
    assert form_revision(refused) == revision_of(document)
    assert SignOff.objects.count() == before
    assert check.call_count == 0


@pytest.mark.parametrize("change", ["grant", "role", "inactive", "password", "module"])
def test_approval_opened_before_account_or_module_change(
    at_stage,
    director,
    module_on,
    change,
    monkeypatch,
):
    document, version = at_stage("in_review")
    session = review_session(director)
    address = document_url("version-approve", document, version)
    shown = signed_submission(
        session.get(address), reason="Reviewed the document and its current version."
    )
    if change == "grant":
        director.user_permissions.clear()
    elif change == "role":
        director.groups.clear()
    elif change == "inactive":
        director.is_active = False
        director.save(update_fields=["is_active"])
    elif change == "password":
        director.set_password(" ".join(("changed", "synthetic", "passphrase")))
        director.save(update_fields=["password"])
    else:
        module_on.is_enabled = False
        module_on.save(update_fields=["is_enabled"])

    check = Mock(wraps=signing_service.check_factors)
    monkeypatch.setattr(signing_service, "check_factors", check)
    result = session.post(address, shown)
    assert (
        result.status_code
        == {"grant": 404, "role": 403, "inactive": 302, "password": 302, "module": 404}[change]
    )
    if result.status_code == 302:
        assert result.url.split("?")[0] == reverse("account_login")
    assert not SignOff.objects.exists()
    version.refresh_from_db()
    assert version.state == "in_review"
    assert check.call_count == 0


@pytest.mark.parametrize("action", ["retire", "version-schedule"])
def test_effective_and_retirement_forms_across_local_midnight(
    at_stage,
    lead,
    director,
    action,
    monkeypatch,
    settings,
):
    settings.TIME_ZONE = "America/New_York"
    instant = datetime(2026, 11, 30, 4, 59, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: instant)
    session = review_session(lead)
    if action == "retire":
        document, _ = at_stage("empty")
        address = document_url(action, document)
        field = "retired_on"
    else:
        document, version = at_stage("approved", signer=director)
        address = document_url(action, document, version)
        field = "effective_from"
    opened = session.get(address)
    revision = form_revision(opened)
    day = opened.context["form"][field].value()
    assert day == instant.astimezone(timezone.get_default_timezone()).date()
    instant += timedelta(minutes=2)
    refused = session.post(
        address,
        {
            "expected_revision": revision,
            field: day.isoformat(),
            "reason": "End of use.",
        },
    )
    assert refused.status_code == 200
    assert "Choose today or a later day." in refused.context["form"].errors[field]
    assert revision_of(document) == revision
    accepted = session.post(
        address,
        {
            "expected_revision": form_revision(refused),
            field: (day + timedelta(days=1)).isoformat(),
            "reason": "End of use.",
        },
    )
    assert accepted.status_code == 302 and revision_of(document) == revision + 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("other_action", ["upload", "retire"])
def test_scheduling_today_against_another_action_commits_only_the_schedule(
    module_on, lead, director, admin, team, pdf, other_action
):
    document = flow_examples.new_document(lead, team)
    version = flow_examples.approved(lead, director, document, pdf)
    document.refresh_from_db()
    revision = document.revision
    today = timezone.localdate()
    start = Barrier(2)

    def schedule():
        return services.schedule_version(
            actor=lead,
            document=document,
            version_id=version.pk,
            effective_from=today,
            expected_revision=revision,
            reason="Release the approved document for use.",
        )

    def other():
        if other_action == "retire":
            return services.retire_document(
                actor=admin,
                document=document,
                retired_on=today,
                reason="Superseded locally.",
                expected_revision=revision,
            )
        return services.add_version(
            actor=admin,
            document=document,
            label="2",
            change_summary="Second issue.",
            upload=pdf,
            expected_revision=revision,
        )

    def run(action):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend = cursor.fetchone()[0]
            start.wait(timeout=15)
            try:
                result = action()
            except ValidationError as error:
                result = error
            return backend, result
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        scheduling, competing = [pool.submit(run, action) for action in (schedule, other)]
        schedule_backend, scheduled = scheduling.result(timeout=30)
        competing_backend, refused = competing.result(timeout=30)
    assert schedule_backend != competing_backend
    assert scheduled.pk == version.pk
    assert isinstance(refused, ValidationError)
    assert any(
        message in str(refused) for message in ("version on its way", "changed after you opened")
    )
    version.refresh_from_db()
    document.refresh_from_db()
    assert version.status(today) == "effective"
    assert document.revision == revision + 1 and document.retired_on is None
    assert list(document.versions.values_list("label", flat=True)) == ["1"]
    assert list(
        AuditEvent.objects.filter(object_type="documents.document", object_id=str(document.pk))
        .order_by("occurred_at")
        .values_list("action", flat=True)
    ) == [
        "document.created",
        "document.version_added",
        "document.version_submitted",
        "document.version_approved",
        "document.version_scheduled",
    ]


@pytest.mark.django_db
def test_the_signature_keeps_the_signed_data_and_the_signers_identity_at_the_time(
    module_on, lead, director, team, pdf
):
    director.first_name = "Alex"
    director.last_name = "Example"
    director.save(update_fields=["first_name", "last_name"])
    document = flow_examples.new_document(lead, team)
    version = flow_examples.approved(lead, director, document, pdf)
    director.groups.clear()
    director.last_name = "Updated"
    director.save(update_fields=["last_name"])
    signature = SignOff.objects.get(pk=version.approval_id)
    signed = json.loads(signature.content)
    assert signed["record"] == {
        "document": {
            "id": document.pk,
            "laboratory_id": document.laboratory_id,
            "number": document.number,
            "title": document.title,
            "type": document.doc_type,
        },
        "version": {
            "id": version.pk,
            "label": version.label,
            "change_summary": version.change_summary,
            # Adapted (master list): the approver signs whether people need to read the version.
            "needs_reading": True,
            "file": {
                "sha256": hashlib.sha256(pdf.data).hexdigest(),
                "size": len(pdf.data),
                "content_type": "application/pdf",
            },
        },
    }
    assert signed["signer"] == {
        "id": director.pk,
        "name": "Alex Example",
        "username": director.username,
        "roles": "Technical staff",
    }
    assert signed["record_id"] == version.pk and signed["record_type"] == "documents.version"
    assert signed["signed_at"] == signature.signed_at.isoformat(timespec="microseconds")
    assert signed["meaning"] == "approved"
    assert signature.checksum == hashlib.sha256(signature.content.encode()).hexdigest()
    assert signoffs.intact(signature)
    for field, new_value in {
        "signed_at": signature.signed_at + timedelta(days=1),
        "signed_by_id": lead.pk,
        "signer_name": "Alex Updated",
        "signer_username": "updated",
        "signer_roles": "Supervisor",
        "record_id": version.pk + 1,
        "record_type": "sample.record",
        "meaning": "reviewed",
        "content": signature.content + " ",
        "checksum": "",
    }.items():
        changed = copy(signature)
        setattr(changed, field, new_value)
        assert not signoffs.intact(changed), field

    audit = AuditEvent.objects.get(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_approved",
    )
    assert audit.actor_id == director.pk and audit.before == {
        "state": "in_review",
        "version": version.pk,
    }
    assert audit.after == {
        "document": document.pk,
        "version": version.pk,
        "label": version.label,
        "state": "approved",
        "size": len(pdf.data),
        "content_type": "application/pdf",
        "sha256": version.sha256,
        "sign_off": signature.pk,
        "meaning": "approved",
        "signer_roles": "Technical staff",
        "signed_at": signature.signed_at.isoformat(),
        "checksum": signature.checksum,
    }


@pytest.mark.django_db
def test_document_detail_shows_the_title_as_signed_after_a_later_title_edit(
    client, module_on, lead, director, tech, team, pdf
):
    document = flow_examples.new_document(lead, team)
    title_at_approval = document.title
    version = flow_examples.approved(lead, director, document, pdf)
    document.refresh_from_db()
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        effective_from=timezone.localdate(),
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )
    document.refresh_from_db()
    updated, _ = services.edit_document(
        actor=lead,
        document=document,
        title="Updated procedure title",
        owner_team=team,
        expected_revision=document.revision,
        reason="Correct the details of the synthetic document.",
    )
    assert json.loads(version.approval.content)["record"]["document"]["title"] == title_at_approval
    client.force_login(tech)
    response = client.get(reverse("documents:detail", args=[document.pk]))
    assert response.status_code == 200
    visible_text = strip_tags(response.content.decode())
    assert updated.title in visible_text
    assert title_at_approval in visible_text


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invalid_step", ["review_no_sender", "draft_with_sender", "time_without_date"]
)
def test_version_constraints_require_a_complete_step_corresponding_to_the_state(
    module_on, lead, team, pdf, invalid_step
):
    document = flow_examples.new_document(lead, team)
    version = flow_examples.upload(lead, document, pdf)
    if invalid_step == "review_no_sender":
        version.state = VersionState.IN_REVIEW
    elif invalid_step == "draft_with_sender":
        version.submitted_by = lead
        version.submitted_at = timezone.now()
    else:
        version.scheduled_at = timezone.now()
    # Ask Django to evaluate the declared database constraints for the unsaved instance.
    with pytest.raises(ValidationError):
        version.validate_constraints()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invalid_step", ["withdraw_no_reason", "approve_unsigned", "date_without_scheduler"]
)
def test_version_constraints_reject_an_incomplete_withdrawal_approval_or_effective_date(
    module_on, lead, team, pdf, invalid_step
):
    document = flow_examples.new_document(lead, team)
    version = flow_examples.upload(lead, document, pdf)
    if invalid_step == "withdraw_no_reason":
        version.state = VersionState.WITHDRAWN
        version.withdrawn_by = lead
        version.withdrawn_at = timezone.now()
    elif invalid_step == "approve_unsigned":
        version.state = VersionState.APPROVED
        version.submitted_by = lead
        version.submitted_at = timezone.now()
    else:
        version.effective_from = timezone.localdate()
    with pytest.raises(ValidationError):
        version.validate_constraints()


@pytest.mark.django_db
def test_failure_to_record_approval_audit_rolls_back_the_whole_step(
    monkeypatch, module_on, lead, director, team, pdf
):
    document = flow_examples.new_document(lead, team)
    version = flow_examples.upload(lead, document, pdf)
    document.refresh_from_db()
    services.submit_version(
        actor=lead,
        document=document,
        version_id=version.pk,
        expected_revision=document.revision,
        reason="The draft is ready for approval.",
    )
    document.refresh_from_db()
    revision = document.revision

    def unavailable(**kwargs):
        assert kwargs["action"] == "document.version_approved"
        raise RuntimeError("Synthetic audit write failure")

    monkeypatch.setattr(services, "record_event", unavailable)
    with pytest.raises(RuntimeError, match="Synthetic audit write failure"):
        services.approve_version(
            actor=director,
            document=document,
            version_id=version.pk,
            expected_revision=revision,
            reason="Checked the draft and its file.",
        )
    document.refresh_from_db()
    version.refresh_from_db()
    assert document.revision == revision
    assert version.state == VersionState.IN_REVIEW and version.approval_id is None
    assert not SignOff.objects.exists()


@pytest.mark.django_db
def test_case_insensitive_labels_apply_to_active_versions_of_the_same_document_only(
    module_on, lead, director, team, pdf
):
    document = flow_examples.new_document(lead, team)
    first = flow_examples.approved(lead, director, document, pdf, label="Rev-A")
    document.refresh_from_db()
    services.schedule_version(
        actor=lead,
        document=document,
        version_id=first.pk,
        effective_from=timezone.localdate(),
        expected_revision=document.revision,
        reason="Release the approved document for use.",
    )
    with pytest.raises(ValidationError) as caught:
        flow_examples.upload(lead, document, pdf, label="rev-a")
    assert list(caught.value.message_dict) == ["label"]
    other = flow_examples.new_document(lead, team, number="QUALITY-OTHER")
    assert flow_examples.upload(lead, other, pdf, label="rev-a").document_id == other.pk


@pytest.mark.django_db
def test_edit_history_shows_the_previous_and_new_title_and_team(client, module_on, lead, team):
    document = flow_examples.new_document(lead, team)
    old_title = document.title
    new_team = type(team).objects.create(name="Specimen logistics", slug="specimen-logistics")
    document, changed = services.edit_document(
        actor=lead,
        document=document,
        title="Revised workflow title",
        owner_team=new_team,
        expected_revision=document.revision,
        reason="Correct the details of the synthetic document.",
    )
    assert changed
    event = AuditEvent.objects.get(
        action="document.edited", object_type="documents.document", object_id=str(document.pk)
    )
    assert (event.before["title"], event.before["owner_team"]) == (old_title, team.pk)
    assert (event.after["title"], event.after["owner_team"]) == (document.title, new_team.pk)
    client.force_login(lead)
    response = client.get(reverse("documents:detail", args=[document.pk]))
    assert response.status_code == 200
    history = (
        response.content.decode().split('id="history-heading"', 1)[1].split("</section>", 1)[0]
    )
    history_text = strip_tags(history)
    assert "Details edited" in history_text
    assert all(
        value in history_text for value in (old_title, document.title, team.name, new_team.name)
    )


def _list_document(lead, team, number, title="Synthetic procedure", kind="procedure"):
    return services.create_document(
        actor=lead, number=number, title=title, doc_type=kind, owner_team=team
    )


def _listed_documents(client, **criteria):
    response = client.get(reverse("documents:list"), criteria)
    assert response.status_code == 200
    return [row.number for row in response.context["page_obj"]]


@pytest.mark.django_db
def test_list_filters_combine_and_in_review_reflects_the_readers_types(
    client, lead, team, module_on, director, policy_approver, tech, pdf
):
    other_team = Team.objects.create(slug="receiving", name="Receiving")
    proc = _list_document(lead, team, "PROC-A", "Receipt procedure")
    policy = _list_document(lead, other_team, "POL-B", "Receipt policy", "policy")
    _list_document(lead, other_team, "FRM-C", "Receipt log", "form")
    for doc in (proc, policy):
        page_examples.submitted(lead, doc, pdf)
    for user, expected in (
        (lead, ["POL-B", "PROC-A"]),
        (director, ["PROC-A"]),
        (policy_approver, ["POL-B"]),
        (tech, []),
    ):
        client.force_login(user)
        assert _listed_documents(client, show="review") == expected
    client.force_login(lead)
    assert _listed_documents(client, q="rEcEiPt", owner_team=other_team.pk) == ["FRM-C", "POL-B"]
    assert _listed_documents(client, show="review", doc_type="policy", owner_team=team.pk) == []
    assert _listed_documents(client, q="pRoC-a") == ["PROC-A"]
    invalid = client.get(reverse("documents:list"), {"doc_type": "unknown"})
    assert invalid.context["filter_form"].has_error("doc_type")
    assert not list(invalid.context["page_obj"])
    assert b'data-kind="error"' in invalid.content


@pytest.mark.django_db
def test_statuses_across_first_effective_and_retirement_days(
    client, lead, team, module_on, director, pdf, monkeypatch
):
    start = timezone.localdate() + timedelta(days=1)
    end = start + timedelta(days=2)
    doc = _list_document(lead, team, "CAL-1")
    version = page_examples.effective(lead, director, doc, pdf, label="A", day=start)
    client.force_login(lead)

    def check(day, status, *, current, retired=False, retiring=False):
        monkeypatch.setattr(timezone, "localdate", lambda: day)
        detail = client.get(reverse("documents:detail", args=[doc.pk]))
        assert detail.status_code == 200
        assert detail.context["versions"][0].status_code == status
        in_effect = detail.context["current"]
        assert (in_effect.pk if in_effect else None) == (version.pk if current else None)
        assert (detail.context["retired"], detail.context["retiring"]) == (retired, retiring)
        assert _listed_documents(client) == ([] if retired else [doc.number])
        assert _listed_documents(client, show="retired") == ([doc.number] if retired else [])
        assert _listed_documents(client, show="every") == [doc.number]

    check(start - timedelta(days=1), "scheduled", current=False)
    check(start, "effective", current=True)
    doc.refresh_from_db()
    services.retire_document(
        actor=lead,
        document=doc,
        expected_revision=doc.revision,
        retired_on=end,
        reason="Superseded synthetic record.",
    )
    check(end - timedelta(days=1), "effective", current=True, retiring=True)
    check(end, "retired", current=False, retired=True)
    check(end + timedelta(days=1), "retired", current=False, retired=True)


@pytest.mark.django_db
def test_current_empty_state_distinguishes_retired_documents_from_no_documents(
    client, lead, team, module_on
):
    client.force_login(lead)
    listing = reverse("documents:list")
    assert b'<p class="vr-empty-title">No documents yet</p>' in client.get(listing).content
    doc = _list_document(lead, team, "ARCHIVED-1")
    services.retire_document(
        actor=lead,
        document=doc,
        retired_on=timezone.localdate(),
        reason="No longer in use.",
        expected_revision=doc.revision,
    )
    assert _listed_documents(client, show="every") == [doc.number]
    assert b'<p class="vr-empty-title">No documents match</p>' in client.get(listing).content


@pytest.mark.django_db
# Adapted (coordinator): Current is the empty value and All is "every" (documents.forms), so that
# the default view carries no chip and All does.
@pytest.mark.parametrize(("show", "chip"), [("", None), ("every", "All")])
def test_show_filter_chip_marks_only_a_nondefault_choice(client, lead, team, module_on, show, chip):
    _list_document(lead, team, "CHIP-1")
    client.force_login(lead)
    response = client.get(reverse("documents:list"), {"show": show})
    actual = [
        item["value"] for item in response.context["active_filters"] if item["name"] == "show"
    ]
    assert actual == ([] if chip is None else [chip])
    assert (b">Clear all</a>" in response.content) == (chip is not None)


@pytest.mark.django_db
def test_first_effective_date_sort_shows_newest_date_first(
    client, lead, team, module_on, director, pdf
):
    dated = _list_document(lead, team, "DATED-1")
    undated = _list_document(lead, team, "UNDATED-2")
    page_examples.effective(lead, director, dated, pdf)
    client.force_login(lead)
    listing = client.get(reverse("documents:list"))
    assert b"sort=-effective" in listing.content
    assert _listed_documents(client, sort="-effective") == [dated.number, undated.number]


@pytest.mark.django_db
def test_all_list_sort_columns_order_records_in_both_directions(
    client, lead, team, module_on, director, pdf, monkeypatch
):
    other_team = Team.objects.create(name="Receiving", slug="receiving")
    first = _list_document(lead, other_team, "A-1", "Zulu", "procedure")
    second = _list_document(lead, team, "B-2", "Alpha", "procedure")
    third = _list_document(lead, team, "C-3", "Middle", "form")
    today = timezone.localdate()
    tomorrow = today + timedelta(days=1)
    page_examples.effective(lead, director, first, pdf, label="Z", day=today)
    page_examples.effective(lead, director, second, pdf, label="A", day=tomorrow)
    client.force_login(lead)
    monkeypatch.setattr(timezone, "localdate", lambda: tomorrow)
    for column, ascending, descending in (
        ("number", ("A-1", "B-2", "C-3"), ("C-3", "B-2", "A-1")),
        ("title", ("B-2", "C-3", "A-1"), ("A-1", "C-3", "B-2")),
        ("doc_type", ("C-3", "A-1", "B-2"), ("A-1", "B-2", "C-3")),
        ("owner_team", ("B-2", "C-3", "A-1"), ("A-1", "B-2", "C-3")),
        ("status", ("A-1", "B-2", "C-3"), ("C-3", "A-1", "B-2")),
    ):
        assert _listed_documents(client, sort=column) == list(ascending), column
        assert _listed_documents(client, sort="-" + column) == list(descending), column
    for column, ordered in (
        ("version", [second.number, first.number]),
        ("effective", [first.number, second.number]),
    ):
        for prefix, expected in (("", ordered), ("-", list(reversed(ordered)))):
            assert _listed_documents(client, sort=prefix + column, doc_type="procedure") == expected
    services.retire_document(
        actor=lead,
        document=third,
        expected_revision=third.revision,
        retired_on=tomorrow,
        reason="Archived form.",
    )
    _list_document(lead, team, "D-4")
    assert _listed_documents(client, sort="status", show="every") == ["A-1", "B-2", "D-4", "C-3"]


@pytest.mark.django_db(transaction=True)
def test_list_total_and_rows_match_when_another_supervisor_retires_a_document(
    client, lead, make_user, team, module_on, monkeypatch
):
    _list_document(lead, team, "STAYS-1")
    retiring = _list_document(lead, team, "LEAVES-2")
    client.force_login(lead)
    retiring_client = Client()
    retiring_client.force_login(make_user("retiring-supervisor", "supervisor"))

    def retire_on_separate_connection():
        try:
            answer = retiring_client.post(
                reverse("documents:retire", args=[retiring.pk]),
                {
                    "expected_revision": retiring.revision,
                    "retired_on": timezone.localdate(),
                    "reason": "No longer in use.",
                },
            )
            assert answer.status_code == 302
        finally:
            connection.close()

    original = Paginator._get_page

    def after_count(paginator, *args, **kwargs):
        result = original(paginator, *args, **kwargs)
        if getattr(paginator.object_list, "model", None) is Document:
            assert paginator.count == 2
            with ThreadPoolExecutor(1) as pool:
                pool.submit(retire_on_separate_connection).result(timeout=15)
        return result

    monkeypatch.setattr(Paginator, "_get_page", after_count)
    listing = client.get(reverse("documents:list"))
    records = listing.context["page_obj"]
    assert Document.objects.get(pk=retiring.pk).retired_on == timezone.localdate()
    assert len(records) == records.paginator.count


@pytest.mark.django_db
def test_clear_all_help_describes_what_happens_to_the_saved_sort(client, module_on, lead, team):
    _list_document(lead, team, "A-1", "Zulu")
    _list_document(lead, team, "B-2", "Alpha")
    client.force_login(lead)
    listing = reverse("documents:list")
    chosen = client.get(listing, {"sort": "title", "doc_type": "procedure"})
    assert f'href="{listing}">Clear all</a>'.encode() in chosen.content
    assert _listed_documents(client) == ["B-2", "A-1"]  # the saved title order
    help_file = Path(__file__).resolve().parents[1] / "docs/pages/documents/list.json"
    help_items = [
        item
        for section in json.loads(help_file.read_text())["sections"]
        for item in section.get("items", [])
    ]
    help_text = next(item["description"] for item in help_items if "Clear all" in item["label"])
    assert "restores the unfiltered list (Current) and the default sort" not in help_text


@pytest.mark.django_db
def test_download_naming_in_architecture_agrees_with_the_actual_filename(
    client, lead, team, module_on, pdf
):
    doc = _list_document(lead, team, "FILE-1")
    version = page_examples.upload(lead, doc, pdf, label="Rev-B")
    client.force_login(lead)
    answer = client.get(reverse("documents:version-file", args=[doc.pk, version.pk]))
    assert answer["Content-Disposition"] == 'attachment; filename="FILE-1-version-Rev-B.pdf"'
    architecture = Path(__file__).resolve().parents[1] / "docs/architecture.md"
    text = " ".join(architecture.read_text().split())
    assert "document's number and the version's id" not in text


@pytest.mark.django_db
def test_historical_approval_shows_the_signers_recorded_roles_and_time(
    client, module_on, lead, director, team, pdf
):
    doc = _list_document(lead, team, "HISTORY-1")
    version = flow_examples.approved(lead, director, doc, pdf)
    doc.refresh_from_db()
    services.withdraw_version(
        actor=lead,
        document=doc,
        version_id=version.pk,
        expected_revision=doc.revision,
        reason="A revision is needed.",
    )
    client.force_login(lead)
    response = client.get(reverse("documents:detail", args=[doc.pk]))
    table = response.content.decode().split('aria-labelledby="versions-heading">', 1)[1]
    shown = strip_tags(table.split("</table>", 1)[0])
    signed_at = timezone.localtime(version.approval.signed_at).strftime("%Y-%m-%d %H:%M")
    assert version.approval.signer_name in shown
    assert (version.approval.signer_roles in shown, signed_at in shown) == (True, True)


def review_migrate(*target):
    call_command("migrate", *target, verbosity=0, interactive=False, stdout=StringIO())


@pytest.mark.django_db(transaction=True)
def test_documents_upgrade_and_rollback_preserve_existing_contacts_accounts_and_grants():
    try:
        review_migrate("documents", "zero")
        review_migrate("core", "0011")
        review_migrate("accounts", "0013")
        old = (
            MigrationExecutor(connection)
            .loader.project_state(
                [
                    ("accounts", "0013_emergency_access_capability"),
                    ("core", "0011_access_record_emergency_use"),
                ]
            )
            .apps
        )
        account = old.get_model("accounts", "User").objects.create(
            username="upgrade-manager", email="manager@example.invalid", first_name="Example"
        )
        old_grant = old.get_model("auth", "Permission").objects.get(
            content_type__app_label="accounts", codename="review_audit_records"
        )
        account.user_permissions.add(old_grant)
        old_contacts = old.get_model("core", "LabContact").objects
        for kind in ["privacy", "security"]:
            old_contacts.create(kind=kind, name=f"Example {kind} office", revision=7)
        expected_contacts = [
            {**row, "laboratory_id": INITIAL_LABORATORY_ID}
            for row in old_contacts.order_by("pk").values()
        ]
        review_migrate()
        upgraded = User.objects.get(pk=account.pk)
        assert (upgraded.username, upgraded.email, upgraded.first_name) == (
            account.username,
            account.email,
            account.first_name,
        )
        assert list(LabContact.objects.order_by("pk").values()) == expected_contacts
        assert not modules.is_enabled("documents")
        new_grants = Permission.objects.filter(
            content_type__app_label="accounts", codename__in=DEMO_APPROVER_CAPABILITIES
        )
        assert set(new_grants.values_list("codename", flat=True)) == set(DEMO_APPROVER_CAPABILITIES)
        assert set(upgraded.user_permissions.values_list("pk", flat=True)) == {old_grant.pk}
        assert not new_grants.filter(group__isnull=False).exists()
        assert not Document.objects.exists() and not SignOff.objects.exists()
        group = Group.objects.create(name="Upgrade approvals")
        group.permissions.add(old_grant.pk, *new_grants)
        upgraded.user_permissions.add(*new_grants)
        with transaction.atomic():
            CapabilityEnd.objects.create(
                user=upgraded, permission=new_grants.first(), ends_at=timezone.now()
            )
        review_migrate("accounts", "0013")
        assert not new_grants.all().exists()
        assert set(group.permissions.values_list("pk", flat=True)) == {old_grant.pk}
        assert set(upgraded.user_permissions.values_list("pk", flat=True)) == {old_grant.pk}
        assert not CapabilityEnd.objects.filter(user=upgraded).exists()
        review_migrate()
        assert not new_grants.filter(user=upgraded).exists()
        assert not new_grants.filter(group=group).exists()
        assert list(LabContact.objects.order_by("pk").values()) == expected_contacts
    finally:
        review_migrate()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kept", ["document", "signoff", "director"])
def test_rollback_refuses_to_remove_recorded_document_signoff_or_director(kept):
    try:
        if kept == "document":
            account = User.objects.create(username="migration-manager")
            team = Team.objects.create(slug="review-upgrades", name="Review upgrades")
            record = Document.objects.create(
                number="REVIEW-1",
                title="Example",
                doc_type="procedure",
                created_by=account,
                owner_team=team,
            )
            target = ("documents", "zero")
            message = "Controlled documents exist"
        elif kept == "director":
            record = LabContact.objects.create(kind="director", name="Example Director")
            target = ("core", "0011")
            message = "A laboratory director is recorded"
        else:
            signer = User.objects.create(username="migration-signer")
            with transaction.atomic():
                record = signoffs.sign(
                    signer=signer,
                    meaning="reviewed",
                    record_type="example.record",
                    record_id=1,
                    facts={"title": "Example"},
                )
            target = ("core", "0011")
            message = "Sign-offs exist"
        with pytest.raises(DatabaseError, match=message):
            review_migrate(*target)
        if kept == "document":
            # Adapted (document reviews): documents 0002 adds nothing this document holds, so it
            # is reversed before 0001 refuses; read the row through the columns 0001 created.
            assert Document.objects.filter(pk=record.pk).values_list("number", flat=True).get() == (
                "REVIEW-1"
            )
        elif kept == "director":
            # The assignment migration has already rolled back when the director guard refuses.
            assert LabContact.objects.filter(pk=record.pk).values("kind", "name").get() == {
                "kind": record.kind,
                "name": record.name,
            }
        else:
            # The signing evidence migration has already rolled back at the sign-off guard.
            assert SignOff.objects.filter(pk=record.pk).values("content", "checksum").get() == {
                "content": record.content,
                "checksum": record.checksum,
            }
    finally:
        review_migrate()


@pytest.fixture
def document_demo_commands(monkeypatch, settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    monkeypatch.setenv("DEMO_PASSWORD", str(uuid4()))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", str(uuid4()))
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")

    def run(command, **options):
        call_command(command, verbosity=0, stdout=StringIO(), stderr=StringIO(), **options)

    return run


@pytest.mark.django_db
def test_repeated_document_seed_and_reset_reproduce_the_examples(document_demo_commands):
    run = document_demo_commands
    run("seed_demo", announce_accounts=True)
    expected = {
        "SOP-CHEM-012": ["effective", "in_review"],
        "POL-PRIV-001": ["retired", "effective"],
        "FRM-SR-004": ["effective"],
        "EXT-ANA-002": ["draft"],
        "SOP-MIC-003": ["retired"],
        "CLI-DESK-001": ["effective"],
    }

    def check_examples():
        today = timezone.localdate()
        assert modules.is_enabled("documents")
        # Adapted (coordinator): the demonstration leaves the laboratory director unnamed (the
        # profile's seed records contacts only on a profile never changed).
        assert not lab_profile.director().is_recorded
        assert {
            doc.number: [v.status(today) for v in doc.versions.order_by("pk")]
            for doc in Document.objects.all()
        } == expected
        from request_forms.models import RequestTemplate

        support = RequestTemplate.objects.get(key="technical-support")
        assert support.instruction.number == "CLI-DESK-001"
        assert VersionFile.objects.count() == Version.objects.count() == 8
        # The documents' sign-offs (the seed also signs a CAPA plan's approval).
        # Adapted (document reviews): six approvals and the two reviews the seed signs.
        signs = list(SignOff.objects.filter(record_type="documents.version"))
        assert sorted(s.meaning for s in signs) == ["approved"] * 6 + ["reviewed"] * 2
        assert all(signoffs.intact(s) for s in signs)
        holder = User.objects.get(username="demo_technical")
        assert services.approvable_types(holder) == {
            "procedure",
            "policy",
            "external",
            "form",
            "client_instruction",
        }
        assert all(s.signed_by_id == holder.pk for s in signs)
        grants = AuditEvent.objects.filter(
            object_type="accounts.user",
            object_id=str(holder.pk),
            action="account.capability_granted",
        )
        assert sorted(g.after["capability"] for g in grants) == sorted(DEMO_APPROVER_CAPABILITIES)
        assert (
            "approves controlled documents" in Announcement.objects.get(title="Demo accounts").body
        )

    check_examples()
    previous = list(SignOff.objects.order_by("pk").values_list("pk", "checksum"))
    audit_count = AuditEvent.objects.count()
    run("seed_demo", announce_accounts=True)
    assert list(SignOff.objects.order_by("pk").values_list("pk", "checksum")) == previous
    assert AuditEvent.objects.count() == audit_count
    manager = User.objects.get(username="demo_supervisor")
    services.create_document(
        actor=manager,
        number="EXTRA",
        title="Example after first seed",
        doc_type="policy",
        owner_team=Team.objects.get(slug="technical"),
    )
    run("reset_demo", announce_accounts=True, interactive=False)
    check_examples()
    assert not Document.objects.filter(number="EXTRA").exists()


@pytest.mark.django_db
def test_demo_announcement_checks_whether_the_procedure_grant_still_works(document_demo_commands):
    run = document_demo_commands
    run("seed_demo")
    technician = User.objects.get(username="demo_technical")
    procedure = technician.user_permissions.get(codename="approve_procedures")
    CapabilityEnd.objects.create(
        user=technician, permission=procedure, ends_at=timezone.now() - timedelta(days=1)
    )
    assert Version.objects.filter(document__doc_type="procedure", state="in_review").exists()
    assert not services.may_approve(technician, "procedure")
    with pytest.raises(CommandError, match="REFUSING TO PUBLISH"):
        run("seed_demo", announce_accounts=True)
    assert not Announcement.objects.filter(title="Demo accounts").exists()


@pytest.mark.django_db
def test_demo_announcement_describes_available_documents_work(document_demo_commands):
    run = document_demo_commands
    run("seed_demo")
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key="documents",
        enabled=False,
        expected_revision=1,
        reason="The example laboratory has closed this module.",
    )
    try:
        run("seed_demo", announce_accounts=True)
    except CommandError as exc:
        assert "REFUSING TO PUBLISH" in str(exc)
    else:
        advertised_work = Announcement.objects.get(title="Demo accounts").body.split(
            "Password for each:"
        )[0]
        assert "controlled documents" not in advertised_work
    assert not modules.is_enabled("documents")


@pytest.mark.django_db
def test_director_form_keeps_concurrent_changes_and_records_who_changed_it(staff):
    Lab.objects.create(name="Example review laboratory")
    first, second = Client(), Client()
    first_admin = staff("first-profile-editor", "admin")
    second_admin = staff("second-profile-editor", "admin")
    first.force_login(first_admin)
    second.force_login(second_admin)
    laboratory = PerformingLaboratory.objects.create(name="Example review site", code="REVIEW")
    profile_url = reverse("lab-profile", args=[laboratory.pk])
    path = reverse("lab-contact-edit", args=[laboratory.pk, "director"])
    first_form = first.get(path).context["form"].initial
    second_form = second.get(path).context["form"].initial
    assert first_form["expected_revision"] == second_form["expected_revision"] == 0
    values = {"name": "Example Director", "reason": "Synthetic appointment"}
    saved = first.post(path, {**first_form, **values})
    assert saved.status_code == 302 and saved.url == profile_url
    stale_values = {"name": "Example Second Director", "reason": "Correction"}
    stale = second.post(path, {**second_form, **stale_values})
    assert stale.status_code == 200
    assert "changed after you opened" in str(stale.context["form"].non_field_errors())
    assert stale.context["form"]["name"].value() == stale_values["name"]
    current = lab_profile.director(laboratory_id=laboratory.pk)
    assert (current.name, current.revision) == (values["name"], 1)
    assert not lab_profile.director().is_recorded
    event = AuditEvent.objects.get(action="lab.contact_changed")
    assert event.actor_id == first_admin.pk and event.reason == values["reason"]
    assert event.after["kind"] == "director" and event.after["name"] == current.name
    assert event.pk in {change.pk for change in first.get(profile_url).context["history"]}
    initial_profile = reverse("lab-profile", args=[INITIAL_LABORATORY_ID])
    assert event.pk not in {change.pk for change in first.get(initial_profile).context["history"]}
    assert event.pk not in {
        change.pk for change in first.get(reverse("security-settings")).context["history"]
    }


@pytest.mark.django_db
def test_contact_form_help_places_director_history_on_the_laboratory_profile(client, staff):
    Lab.objects.create(name="Example review laboratory")
    client.force_login(staff("review-profile-help", "admin"))
    response = client.get(reverse("lab-contact-edit", args=[INITIAL_LABORATORY_ID, "director"]))
    help_text = response.context["page_documentation"]
    history_item = next(
        item
        for section in help_text["sections"]
        for item in section.get("items", [])
        if item["label"] == "History"
    )
    description = history_item["description"].lower()
    assert "selected laboratory" in description and "profile history" in description
    assert "security settings" in description and "security and privacy contact" in description
    assert "original performing laboratory" in description


def test_stale_edit_shows_current_owner_separately_from_the_edit_being_kept(
    at_stage,
    lead,
    admin,
    team,
):
    document, _ = at_stage("empty")
    first, second = review_session(lead), review_session(admin)
    address = document_url("edit", document)
    old_revision = form_revision(first.get(address))
    new_team = Team.objects.create(name="Sample receipt", slug="sample-receipt")
    assert (
        second.post(
            address,
            {
                "reason": "Clarify the details of the document.",
                "title": document.title,
                "owner_team": new_team.pk,
                "expected_revision": form_revision(second.get(address)),
            },
        ).status_code
        == 302
    )
    refused = first.post(
        address,
        {
            "reason": "Clarify the details of the document.",
            "title": "Updated inventory",
            "owner_team": team.pk,
            "expected_revision": old_revision,
        },
    )
    assert form_revision(refused) == old_revision + 1
    assert b"changed after you opened" in refused.content
    assert int(refused.context["form"]["owner_team"].value()) == team.pk
    document.refresh_from_db()
    assert document.owner_team == new_team
    # All teams appear as selectable options, including unrelated teams. The person needs
    # to be able to tell which one the other supervisor just saved before retrying.
    rendered_forms = re.findall(r"<form\b[^>]*>.*?</form>", refused.content.decode(), re.S | re.I)
    edit_form = next(fragment for fragment in rendered_forms if 'name="title"' in fragment)
    reference = re.sub(r"<select\b[^>]*>.*?</select>", "", edit_form, flags=re.S | re.I)
    assert new_team.name in strip_tags(reference), "Current owner missing from the edit form"


@pytest.mark.django_db(transaction=True)
def test_redrawn_retirement_shows_current_version_and_revision_from_the_same_reading(
    at_stage,
    admin,
    lead,
    director,
    pdf,
    monkeypatch,
):
    document, _ = at_stage("empty")
    retiring = review_session(lead)
    scheduling = review_session(admin)
    address = document_url("retire", document)
    opened_revision = form_revision(retiring.get(address))
    approved = flow_examples.approved(admin, director, document, pdf)
    schedule_url = document_url("version-schedule", document, approved)
    before_schedule = form_revision(scheduling.get(schedule_url))
    original_current = views._current

    def schedule():
        try:
            answer = scheduling.post(
                schedule_url,
                {
                    "reason": "Release the approved document for use.",
                    "expected_revision": before_schedule,
                    "effective_from": timezone.localdate(),
                },
            )
            assert answer.status_code == 302
        finally:
            connection.close()

    def current_while_redrawing(record):
        with ThreadPoolExecutor(1) as pool:
            pool.submit(schedule).result(timeout=20)
        return original_current(record)

    monkeypatch.setattr(views, "_current", current_while_redrawing)
    refused = retiring.post(
        address,
        {
            "expected_revision": opened_revision,
            "retired_on": timezone.localdate(),
            "reason": "This form was opened while the document was empty.",
        },
    )
    assert refused.status_code == 200 and b"changed after you opened" in refused.content
    current = refused.context["current"]
    shown = (current.pk if current else None, form_revision(refused))
    # Either complete reading is consistent. Only the scheduling commit makes this version current.
    assert shown in ((None, before_schedule), (approved.pk, before_schedule + 1))


@pytest.mark.parametrize("later_change", ["schedule", "retire"])
def test_edit_form_open_before_schedule_or_retirement_retains_input_and_can_be_retried(
    at_stage,
    admin,
    lead,
    director,
    team,
    later_change,
):
    stage = "approved" if later_change == "schedule" else "effective"
    document, version = at_stage(stage, signer=director)
    first, second = review_session(lead), review_session(admin)
    address = document_url("edit", document)
    old_revision = form_revision(first.get(address))
    if later_change == "schedule":
        competing = document_url("version-schedule", document, version)
        values = {
            "reason": "Release the approved document for use.",
            "effective_from": timezone.localdate(),
        }
    else:
        competing = document_url("retire", document)
        values = {"retired_on": timezone.localdate(), "reason": "No longer used."}
    assert (
        second.post(
            competing,
            {
                **values,
                "expected_revision": form_revision(second.get(competing)),
            },
        ).status_code
        == 302
    )
    typed = {
        "reason": "Clarify the details of the document.",
        "title": "Edited inventory",
        "owner_team": team.pk,
    }
    refused = first.post(address, {**typed, "expected_revision": old_revision})
    assert refused.status_code == 200 and b"changed after you opened" in refused.content
    assert refused.context["form"]["title"].value() == typed["title"]
    initial_title = document.title
    document.refresh_from_db()
    assert document.title == initial_title
    assert (
        first.post(address, {**typed, "expected_revision": form_revision(refused)}).status_code
        == 302
    )
    document.refresh_from_db()
    assert document.title == typed["title"] and document.revision == old_revision + 2


@pytest.mark.django_db(transaction=True)
def test_deactivation_waits_for_an_approval_already_being_committed(at_stage, director):
    document, version = at_stage("in_review")
    attempted = Event()
    worker_pid = []

    def deactivate():
        try:
            actor = User.objects.get(pk=director.pk)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                worker_pid.append(cursor.fetchone()[0])
            attempted.set()
            actor.is_active = False
            actor.save(update_fields=["is_active"])
        finally:
            connection.close()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            approved = services.approve_version(
                actor=director,
                document=document,
                version_id=version.pk,
                expected_revision=document.revision,
                reason="Checked the draft and its file.",
            )
            future = pool.submit(deactivate)
            assert attempted.wait(timeout=10)
            with connection.cursor() as cursor:
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    cursor.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", worker_pid
                    )
                    if cursor.fetchone()[0]:
                        break
                    sleep(0.01)
                else:
                    pytest.fail(
                        "PostgreSQL did not observe the deactivation waiting for this commit"
                    )
        future.result(timeout=10)
    director.refresh_from_db()
    version.refresh_from_db()
    assert not director.is_active
    assert version.approval_id == approved.approval_id and version.state == "approved"
    assert signoffs.intact(version.approval)


def test_admin_grants_document_approval_capabilities_with_last_days_in_access_review(
    make_user,
    client,
):
    from accounts import grant_ends
    from accounts.roles import CAPABILITIES
    from accounts.tests.test_grant_ends import change
    from audit_review import access_report

    owner = make_user("deployment-owner", "admin", is_superuser=True, is_staff=True)
    holder = make_user("named-approver", "technical")
    client.force_login(owner)
    permissions = Permission.objects.filter(
        content_type__app_label="accounts",
        codename__in=DEMO_APPROVER_CAPABILITIES,
    )
    days = {
        code: grant_ends.today() + timedelta(days=i)
        for i, code in enumerate(DEMO_APPROVER_CAPABILITIES, start=2)
    }
    form, answer = change(
        client,
        holder,
        user_permissions=list(permissions.values_list("pk", flat=True)),
        **{f"last_day_{code}": day.isoformat() for code, day in days.items()},
    )
    assert all(f"shown_last_day_{code}" in form.fields for code in days)
    assert answer.status_code == 302
    for code, day in days.items():
        listed = access_report.describe(list(access_report.accounts({"capability": code})))
        row = next(entry for entry in listed if entry.username == holder.username)
        item = next(entry for entry in row.capabilities if entry.text == CAPABILITIES[code])
        assert item.note.startswith(f"Directly, last day {day.isoformat()}")
    assert services.approvable_types(holder) == set(APPROVER_CAPABILITIES)


@pytest.mark.parametrize("action", ["schedule", "retire"])
def test_366_day_limit_includes_the_last_day_and_refuses_one_day_beyond(
    at_stage,
    lead,
    director,
    action,
):
    stage = "approved" if action == "schedule" else "empty"
    document, version = at_stage(stage, signer=director)
    if action == "schedule":
        address = document_url("version-schedule", document, version)
        date_field = "effective_from"
    else:
        address = document_url("retire", document)
        date_field = "retired_on"
    session = review_session(lead)
    data = {"expected_revision": form_revision(session.get(address)), "reason": "End of use."}
    today = timezone.localdate()
    response = session.post(address, {**data, date_field: today + timedelta(days=367)})
    assert response.status_code == 200
    assert "366" in str(response.context["form"].errors[date_field])
    last_day = today + timedelta(days=366)
    response = session.post(address, {**data, date_field: last_day})
    assert response.status_code == 302
    record = version if action == "schedule" else document
    record.refresh_from_db()
    assert getattr(record, date_field) == last_day


def test_uploader_needs_an_independent_approver_even_with_approval_capability(at_stage, lead):
    document, version = at_stage("in_review")
    assert version.created_by_id == version.submitted_by_id == lead.pk
    session = review_session(grant(lead, "approve_procedures"))
    address = document_url("version-approve", document, version)
    assert session.get(address).status_code == 302
    result = session.post(
        address, {"expected_revision": revision_of(document), "confirm_password": PASSWORD}
    )
    assert result.status_code == 200
    version.refresh_from_db()
    assert version.state == "in_review" and version.approval_id is None


def test_upgrade_release_note_accounts_for_visible_profile_changes_with_module_off(admin):
    Lab.objects.create(name="Existing laboratory")
    assert not modules.is_enabled("documents")
    session = review_session(admin)
    profile = session.get(reverse("lab-profile", args=[INITIAL_LABORATORY_ID]))
    assert profile.status_code == 200 and b'id="director-heading"' in profile.content
    assert session.get(document_url("list")).status_code == 404
    release_note = (
        Path(__file__).resolve().parents[1] / "changelog.d/2026-12-01-controlled-documents.md"
    )
    assert "an upgraded laboratory sees no change until" not in release_note.read_text()


def test_retiring_a_document_without_a_version_describes_what_staff_can_use(at_stage, lead):
    document, _ = at_stage("empty")
    day = timezone.localdate() + timedelta(days=2)
    session = review_session(lead)
    address = document_url("retire", document)
    response = session.post(
        address,
        {
            "expected_revision": form_revision(session.get(address)),
            "reason": "Never issued.",
            "retired_on": day,
        },
    )
    assert response.status_code == 302
    detail = session.get(response.url)
    assert detail.context["retiring"] and detail.context["current"] is None
    assert b"No version in effect" in detail.content
    main = detail.content.split(b"<main ", 1)[1].split(b"</main>", 1)[0]
    assert b"Until then its version in effect stays in use." not in main


def test_read_documentation_distinguishes_role_refusal_from_module_off(
    at_stage,
    make_user,
    module_on,
):
    document, _ = at_stage("empty")
    session = review_session(make_user("unassigned-employee"))
    address = document_url("detail", document)
    assert session.get(address).status_code == 403
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert session.get(address).status_code == 404
    architecture = Path(__file__).resolve().parents[1] / "docs/architecture.md"
    prose = " ".join(architecture.read_text().split())
    assert "needs a laboratory role and the module on (404 otherwise)" not in prose
