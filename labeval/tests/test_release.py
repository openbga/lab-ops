"""Release is a laboratory decision, signed twice over exactly the same facts."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.http import Http404
from django.utils import timezone

from accounts.models import User
from accounts.roles import SOFTWARE_RELEASE_CAPABILITY
from attachments import scan_job
from attachments.inspection import inspect_bytes
from core import signoffs
from core.models import AuditEvent, LabModule, SigningPolicy, SignOff
from labeval import exceptions, plans, register, release, testing
from labeval.models import ReleaseDecision, SoftwareVersion
from tests.signing_helpers import history_fields, signing_data

from .testing_setup import approve, approved

pytestmark = pytest.mark.django_db


def person(name, role):
    user = User.objects.create_user(
        name, f"{name}@example.invalid", password=secrets.token_urlsafe(24)
    )
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


def grant(user):
    user.user_permissions.add(Permission.objects.get(codename=SOFTWARE_RELEASE_CAPABILITY))


@pytest.fixture
def quality():
    user = person("quality", "technical")
    grant(user)
    return user


@pytest.fixture
def plan():
    return approved(person("operator", "supervisor"))


def args(plan, user=None):
    system = plan.version.system
    system.refresh_from_db()
    return dict(
        actor=user or system.owner,
        pk=system.pk,
        revision=system.revision,
        version_pk=plan.version_id,
    )


def script(plan, source=None):
    return testing.add_test(
        **args(plan),
        plan_pk=plan.pk,
        title="Weekends",
        kind="scripted",
        steps="Print calendar",
        expected="Seven columns",
        requirements=list(plan.requirements.all()),
        source=source,
        reason="Verify the complete week in the calendar.",
    )


def run(test, passed=True, **extra):
    return testing.record_run(
        **args(test.plan),
        plan_pk=test.plan_id,
        test_pk=test.pk,
        actual="Calendar printed",
        passed=passed,
        **({"reason": "Record the calendar print check."} | extra),
    )


def signature(plan, user, capacity, decision=None):
    data = args(plan, user)
    version = SoftwareVersion.objects.get(pk=plan.version_id)
    return dict(
        **data,
        capacity=capacity,
        password_hash=user.password,
        decision_pk=decision.pk if decision else None,
        shown=release.signing_key(user, version, decision),
    )


def start(plan, user=None, capacity="owner", outcome="approved", **options):
    return release.sign_release(
        **signature(plan, user or plan.version.system.owner, capacity),
        outcome=outcome,
        reason="Review complete",
        **options,
    )


def finish(plan, quality, decision):
    return release.sign_release(**signature(plan, quality, "quality", decision))


def test_readiness_corrections_are_signed_and_permanent(plan, quality):
    run(script(plan))
    item = release.add_item(
        **args(plan), question="All copies updated?", reason="Staff need the current schedule."
    )
    with pytest.raises(ValidationError, match="already"):
        release.add_item(**args(plan), question="  All copies updated?")
    with pytest.raises(ValidationError, match="readiness"):
        start(plan)
    with pytest.raises(ValidationError):
        release.answer_item(**args(plan), item_pk=item.pk, note=" ")
    original = release.answer_item(
        **args(plan), item_pk=item.pk, note="Yes", reason="Reviewed the distributed copies."
    )
    with pytest.raises(ValidationError):
        release.answer_item(**args(plan), item_pk=item.pk, note="Some")
    updated = release.answer_item(
        **args(plan), item_pk=item.pk, note="Two archived", reason="Clarified"
    )
    assert list(item.answers.all()) == [updated, original]
    decision = start(plan)
    assert not decision.complete
    assert not plan.version.system.versions.get().approved_on
    done = finish(plan, quality, decision)
    assert done.complete
    plan.version.refresh_from_db()
    version = plan.version
    assert release.approved_decision(version) == done
    assert version.status == "approved" and version.approved_on
    record = signoffs.signed(done.owner_sign_off)["record"]
    assert signoffs.signed(done.quality_sign_off)["record"] == record
    assert record["readiness"][0]["answers"][0]["note"] == "Two archived"
    assert len(record["readiness"][0]["answers"]) == 2
    assert done.quality_sign_off.signed_by == quality
    assert done.owner_sign_off.signed_by == version.system.owner
    assert AuditEvent.objects.filter(action="labeval.release_signed").count() == 2
    for change in (
        lambda: item.answers.filter(pk=updated.pk).update(note="no"),
        lambda: version.decisions.all().delete(),
        lambda: version.decisions.update(reason="Different"),
        lambda: version.decisions.update(quality_sign_off=None),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    with pytest.raises(ValidationError):
        release.answer_item(**args(plan), item_pk=item.pk, note="After", reason="Later")
    with pytest.raises(ValidationError):
        exceptions.raise_exception(**args(plan), happened="Delay", effect="Missed copy")


def test_rejection_retains_gaps_and_both_signatures(plan, quality):
    with pytest.raises(ValidationError, match="uncovered"):
        start(plan)
    check = script(plan)
    with pytest.raises(ValidationError, match="results"):
        start(plan)
    issue = exceptions.raise_exception(
        **args(plan),
        happened="Delay",
        effect="Print queue busy",
        reason="Investigate the effect of the print delay.",
    )
    first = start(plan, quality, "quality", outcome="rejected")
    owner = plan.version.system.owner
    rejected = release.sign_release(**signature(plan, owner, "owner", first))
    assert rejected.complete
    assert rejected.owner_sign_off.meaning == rejected.quality_sign_off.meaning == "rejected"
    assert release.decision_holds(rejected)
    assert not plan.version.system.approved
    run(check)
    with pytest.raises(ValidationError, match="open exception"):
        start(plan)
    with pytest.raises(ValidationError):
        exceptions.resolve_exception(
            **args(plan), exception_pk=issue.pk, outcome="corrected", correction="Cleared queue"
        )
    exceptions.resolve_exception(
        **args(plan),
        exception_pk=issue.pk,
        outcome="corrected",
        correction="Cleared queue",
        retest_note="Printed again without delay",
    )
    grant(owner)
    approved = finish(plan, owner, start(plan))
    assert approved.owner_sign_off != approved.quality_sign_off
    assert plan.version.decisions.count() == 2
    assert signoffs.signed(rejected.owner_sign_off)["record"]["exceptions"][0]["resolution"] is None


def test_revising_a_plan_never_hides_an_open_failure(plan, quality):
    original = script(plan)
    before = run(original)
    failed = run(original, False)
    later = run(original)
    other = run(script(plan))
    second = plans.start_plan(**args(plan), reason="Review omissions")
    with pytest.raises(ValidationError, match="approved plan"):
        start(second)
    second = approve(plan.created_by, second)
    adopted = script(second, source=original)
    passed = run(adopted)
    with pytest.raises(ValidationError, match="failure"):
        start(second)
    issue = exceptions.raise_exception(
        **args(second),
        failure=failed,
        happened="Truncated",
        effect="Missing weekends",
        reason="Follow up the failure from the earlier plan revision.",
    )
    with pytest.raises(ValidationError):
        exceptions.raise_exception(
            **args(second), failure=failed, happened="Duplicate", effect="Duplicate"
        )
    for invalid in (failed, before, other, None):
        with pytest.raises(ValidationError):
            exceptions.resolve_exception(
                **args(second),
                exception_pk=issue.pk,
                outcome="corrected",
                correction="Widened paper",
                retest=invalid,
            )
    assert list(exceptions.retests(issue)) == [later, passed]
    assert testing.coverage(plan).failures == [failed]
    exceptions.resolve_exception(
        **args(second),
        exception_pk=issue.pk,
        outcome="corrected",
        correction="Widened paper",
        retest=passed,
    )
    assert not testing.coverage(plan).failures
    assert original.runs.get(pk=failed.pk).passed is False
    with pytest.raises(ValidationError, match="exception"):
        run(adopted, corrects=passed, reason="Change run")
    done = finish(second, quality, start(second))
    assert done.complete
    record = signoffs.signed(done.owner_sign_off)["record"]
    assert len(record["plans"]) == 2
    assert record["exceptions"][0]["resolution"]["retest"] == passed.pk
    with pytest.raises(DatabaseError), transaction.atomic():
        issue.delete()


def test_acceptance_limits_require_explicit_limited_decision(plan, quality):
    test = script(plan)
    failed = run(test, False)
    issue = exceptions.raise_exception(
        **args(plan),
        happened="Truncated",
        effect="Weekdays only",
        failure=failed,
        reason="Review the omitted weekend days before signing.",
    )
    with pytest.raises(ValidationError, match="exception"):
        run(test, corrects=failed, reason="Wrong month")
    for options in (dict(reason=" "), dict(reason="Accepted", correction="Also corrected")):
        with pytest.raises(ValidationError):
            exceptions.resolve_exception(
                **args(plan), exception_pk=issue.pk, outcome="accepted", **options
            )
    result = exceptions.resolve_exception(
        **args(plan),
        exception_pk=issue.pk,
        outcome="accepted",
        reason="Only used on weekdays",
        limits="Weekdays",
    )
    with pytest.raises(ValidationError, match="already"):
        exceptions.resolve_exception(
            **args(plan), exception_pk=issue.pk, outcome="accepted", reason="Duplicate"
        )
    assert not testing.coverage(plan).failures
    with pytest.raises(ValidationError, match="limits"):
        start(plan)
    with pytest.raises(ValidationError):
        start(plan, outcome="limited", limits=" ")
    grant(quality)
    done = finish(plan, quality, start(plan, outcome="limited", limits=result.limits))
    plan.version.refresh_from_db()
    assert plan.version.limits == "Weekdays"
    assert release.approved_decision(plan.version) == done


def test_signatures_require_current_roles_capabilities_and_facts(plan, quality):
    run(script(plan))
    owner = plan.version.system.owner
    admin = person("admin", "admin")
    for who, capacity in ((admin, "quality"), (admin, "owner"), (quality, "owner")):
        with pytest.raises(PermissionDenied):
            start(plan, who, capacity)
    first = start(plan, quality, "quality")
    quality.user_permissions.clear()
    with pytest.raises(ValidationError, match="eligible"):
        release.sign_release(**signature(plan, owner, "owner", first))
    grant(quality)
    first = start(plan)
    with pytest.raises(ValidationError):
        release.sign_release(**signature(plan, owner, "owner", first))
    attempt = signature(plan, quality, "quality", first)
    with pytest.raises(ValidationError, match="password"):
        release.sign_release(**attempt | {"password_hash": "wrong"})
    with pytest.raises(ValidationError, match="changed"):
        release.sign_release(**attempt | {"shown": "a" * 64})
    with pytest.raises(ValidationError, match="cannot change"):
        release.sign_release(**attempt, outcome="rejected")
    release.add_item(
        **args(plan), question="Copies checked?", reason="Check the printed copies before release."
    )
    with pytest.raises(ValidationError, match="changed"):
        release.sign_release(**attempt)
    with pytest.raises(ValidationError, match="changed"):
        finish(plan, quality, first)
    negative = start(plan, outcome="rejected")
    owner.groups.clear()
    with pytest.raises(ValidationError, match="eligible"):
        finish(plan, quality, negative)
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    with pytest.raises(Http404):
        finish(plan, quality, negative)
    assert not ReleaseDecision.objects.filter(
        owner_sign_off__isnull=False, quality_sign_off__isnull=False
    ).exists()


def test_new_approval_replaces_previous_atomically_and_history_stays_valid(
    plan, quality, monkeypatch
):
    run(script(plan))
    first = finish(plan, quality, start(plan))
    version = plan.version
    version.refresh_from_db()
    system = version.system
    owner = system.owner
    with pytest.raises(DatabaseError), transaction.atomic():
        system.versions.update(limits="Unrecorded")
    system.refresh_from_db()
    next_version = register.add_version(
        actor=owner,
        pk=system.pk,
        revision=system.revision,
        label="3",
        supplier=version.supplier,
        configuration="New format",
        intended_use=version.intended_use,
        risk_level=version.risk_level,
        risk_reason="New paper",
        changes="Wider",
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        SoftwareVersion.objects.filter(pk=next_version.pk).update(
            approved_on=version.approved_on, status="approved"
        )
    system.refresh_from_db()
    next_plan = plans.start_plan(
        actor=owner,
        pk=system.pk,
        version_pk=next_version.pk,
        revision=system.revision,
        reason="Plan checks for the new paper format.",
    )
    plans.add_requirement(
        **args(next_plan),
        plan_pk=next_plan.pk,
        method="no_test",
        rationale="Border only",
        description="Calendar border",
        risk_level=version.risk_level,
        reason="Review the impact of the new border.",
    )
    next_plan = approve(owner, next_plan)
    negative = finish(next_plan, quality, start(next_plan, outcome="rejected"))
    assert negative.complete and system.approved == version
    ready = start(next_plan, quality, "quality")
    data = signature(next_plan, owner, "owner", ready)
    count = SignOff.objects.count()
    with monkeypatch.context() as patch:

        def refuse(*args, **kwargs):
            raise RuntimeError("No event")

        patch.setattr(release, "event", refuse)
        with pytest.raises(RuntimeError, match="No event"):
            release.sign_release(**data)
    assert system.approved == version and SignOff.objects.count() == count
    ready.refresh_from_db()
    assert not ready.complete
    done = release.sign_release(**data)
    version.refresh_from_db()
    next_version.refresh_from_db()
    assert system.approved == next_version
    assert version.retired_on == next_version.approved_on
    assert release.approved_decision(version) == first
    assert release.approved_decision(next_version) == done


@pytest.mark.django_db(transaction=True)
def test_only_one_second_signature_can_commit(plan, quality):
    run(script(plan))
    pending = start(plan)
    data = signature(plan, quality, "quality", pending)
    ready = Barrier(2)

    def confirm():
        try:
            ready.wait(timeout=10)
            return release.sign_release(**data).complete
        except ValidationError:
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: confirm(), range(2)))
    assert sorted(results) == [False, True]
    assert AuditEvent.objects.filter(action="labeval.release_signed").count() == 2


def url(plan, name, *extra):
    from django.urls import reverse

    return reverse(f"labeval:{name}", args=[plan.version.system_id, plan.version_id, *extra])


def test_run_hold_prevents_release_and_download_but_preserves_corrections(
    plan, client, settings, monkeypatch
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    test = script(plan)
    first = run(test, files=[inspect_bytes("columns.txt", b"Seven days")])
    evidence = first.evidence.get()
    client.force_login(plan.version.system.owner)
    download = url(plan, "run-evidence", plan.pk, test.pk, first.pk, evidence.pk)
    assert client.get(download).status_code == 403
    with pytest.raises(ValidationError, match="Awaiting scan"):
        start(plan)
    monkeypatch.setattr("attachments.clamd.scan", lambda data: False)
    scan_job.run(timezone.now())
    corrected = run(test, corrects=first, reason="Correct the day count.")
    assert corrected.corrects_id == first.pk
    page = client.get(url(plan, "test-detail", plan.pk, test.pk)).content
    assert download.encode() not in page and b"Quarantined" in page
    assert client.get(download).status_code == 403
    assert b"Withdraw this version" in client.get(url(plan, "release-detail")).content
    with pytest.raises(ValidationError, match="threat"):
        start(plan)
    assert not ReleaseDecision.objects.exists()


def test_release_pages_expose_open_work_and_no_mutations_to_readers(plan, quality, client):
    version = plan.version
    owner = version.system.owner
    admin = person("admin", "admin")
    reader = person("reader", "technical")
    first = script(plan)
    failed = run(first, False)
    issue = exceptions.raise_exception(
        **args(plan),
        happened="Days lost",
        effect="Wrong week",
        failure=failed,
        reason="Track the week cutoff as a release issue.",
    )
    item = release.add_item(
        **args(plan), question="Staff trained?", reason="Operators need to know the print layout."
    )
    second = plans.start_plan(**args(plan), reason="Check the layout")
    client.force_login(owner)
    assert b"Cannot sign" in client.get(url(plan, "release-detail")).content
    second = approve(owner, second)
    page = client.get(url(second, "release-sign"))
    assert page.status_code == 200
    for value in (
        f"Run {failed.pk}",
        "Days lost",
        "Wrong week",
        "Includes weekends",
        "Staff trained?",
        "Not approved",
        "Calendar printed",
        "Unanswered",
    ):
        assert value.encode() in page.content
    assert [c[0] for c in page.context["form"].fields["outcome"].choices] == ["rejected"]
    client.force_login(reader)
    detail = client.get(url(plan, "release-detail"))
    assert detail.status_code == 200
    assert url(plan, "exception-add").encode() not in detail.content
    assert url(plan, "release-sign").encode() not in detail.content
    for name, extra in (
        ("exception-add", []),
        ("exception-resolve", [issue.pk]),
        ("readiness-add", []),
        ("readiness-answer", [item.pk]),
        ("release-sign", []),
    ):
        assert client.get(url(plan, name, *extra)).status_code == 403
        assert client.post(url(plan, name, *extra)).status_code == 403
    client.force_login(admin)
    assert client.get(url(plan, "release-sign")).status_code == 403
    client.force_login(quality)
    assert client.get(url(plan, "release-sign")).status_code == 200
    assert client.get(url(plan, "readiness-add")).status_code == 403
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    assert client.get(url(plan, "release-detail")).status_code == 404


def test_signed_forms_recheck_password_rendering_and_staleness(plan, client, quality):
    owner = plan.version.system.owner
    password = secrets.token_urlsafe(24)
    for user in [owner, quality]:
        user.set_password(password)
        user.save(update_fields=["password"])
    run(script(plan))
    client.force_login(owner)
    page = url(plan, "release-sign")
    data = {
        **client.get(page).context["form"].initial,
        **history_fields(owner, "eval", plan.version.system_id),
        "outcome": "approved",
        "reason": "Fit for use",
        **signing_data(owner, password),
    }
    wrong = client.post(page, data | {"confirm_password": "wrong"})
    assert "confirm_password" in wrong.context["form"].errors
    assert b"Fit for use" in wrong.content and b'value="wrong"' not in wrong.content
    tampered = client.post(page, data | {"shown_digest": "0" * 64})
    assert release.STALE.encode() in tampered.content
    assert password.encode() not in tampered.content
    assert not plan.version.decisions.exists()
    result = client.post(page, data)
    assert result.url == url(plan, "release-detail")
    pending = plan.version.decisions.get()
    confirm = url(plan, "release-confirm", pending.pk)
    assert client.get(confirm).status_code == 403
    client.force_login(quality)
    second = client.get(confirm)
    assert b"Fit for use" in second.content
    assert "outcome" not in second.context["form"].fields
    assert "reason" not in second.context["form"].fields
    request_data = (
        second.context["form"].initial
        | signing_data(quality, password)
        | {
            "history_boundary": second.context["form"]["history_boundary"].value(),
        }
    )
    changed = client.post(confirm, request_data | {"outcome": "rejected"})
    assert b"cannot change the proposed decision" in changed.content
    assert not plan.version.system.approved
    run(plan.tests.get())
    stale = client.post(confirm, request_data)
    assert release.DECISION_CHANGED.encode() in stale.content
    assert not plan.version.system.approved
    assert password.encode() not in stale.content
    client.force_login(owner)
    ready = client.get(page).context["form"]
    assert (
        client.post(
            page,
            data
            | ready.initial
            | {
                "history_boundary": ready["history_boundary"].value(),
            },
        ).status_code
        == 302
    )
    client.force_login(quality)
    confirm = url(plan, "release-confirm", plan.version.decisions.first().pk)
    ready = client.get(confirm).context["form"]
    assert (
        client.post(
            confirm,
            ready.initial
            | signing_data(quality, password)
            | {
                "history_boundary": ready["history_boundary"].value(),
            },
        ).status_code
        == 302
    )
    detail = client.get(url(plan, "release-detail"))
    assert b"Approved from" in detail.content and b"SHA-256" in detail.content
    assert url(plan, "release-sign").encode() not in detail.content


def test_answer_validation_and_scoped_urls(plan, client):
    owner = plan.version.system.owner
    client.force_login(owner)
    item = release.add_item(
        **args(plan), question="Reviewed?", reason="Confirm review before release."
    )
    urlpath = url(plan, "readiness-answer", item.pk)
    initial = client.get(urlpath).context["form"].initial
    response = client.post(urlpath, initial | {"note": "Yes"})
    assert "reason" in response.context["form"].errors
    assert (
        client.post(
            urlpath, initial | {"note": "Yes", "reason": "Reviewed at handover."}
        ).status_code
        == 302
    )
    corrected = client.get(urlpath)
    assert b"Correct answer" in corrected.content
    data = corrected.context["form"].initial | {"note": "No"}
    bad = client.post(urlpath, data)
    assert "reason" in bad.context["form"].errors
    assert client.post(urlpath, data | {"reason": "Correcting"}).status_code == 302
    assert b"Earlier answer" in client.get(url(plan, "release-detail")).content
    assert client.get(url(plan, "readiness-answer", item.pk + 100)).status_code == 404


def test_database_protects_linked_results_and_closed_readiness(plan, quality):
    actor = plan.version.system.owner
    item = release.add_item(
        **args(plan), question="Press ready?", reason="Verify that the print tray is set."
    )
    release.answer_item(
        **args(plan), item_pk=item.pk, note="Yes", reason="The tray print check passed."
    )
    with pytest.raises(DatabaseError, match="reason"), transaction.atomic():
        item.answers.create(note="Changed silently", created_by=actor)
    check = script(plan)
    failed = run(check, False)
    later = run(check)
    with pytest.raises(DatabaseError, match="effective result"), transaction.atomic():
        plan.version.exceptions.create(
            failure=later, happened="Wrong link", effect="Passed", created_by=actor
        )
    issue = exceptions.raise_exception(
        **args(plan),
        failure=failed,
        happened="Folded",
        effect="Hard to read",
        reason="Track the legibility issue until corrected.",
    )
    exceptions.resolve_exception(
        **args(plan),
        exception_pk=issue.pk,
        outcome="corrected",
        correction="Changed paper",
        retest=later,
    )
    for linked in [failed, later]:
        with pytest.raises(DatabaseError, match="refers"), transaction.atomic():
            check.runs.create(
                corrects=linked,
                ran_by=actor,
                reason="Another",
                actual="Changed",
                passed=True,
                evidence_count=0,
            )
    finish(plan, quality, start(plan))
    with pytest.raises(DatabaseError, match="under validation"), transaction.atomic():
        item.answers.create(note="Later", reason="More", created_by=actor)
    with pytest.raises(DatabaseError, match="under validation"), transaction.atomic():
        plan.version.exceptions.create(happened="Later", effect="More", created_by=actor)
    with pytest.raises(DatabaseError, match="under validation"), transaction.atomic():
        plan.version.readiness.create(question="Signatures complete?", created_by=actor)


@pytest.mark.parametrize("owner_first", [True, False])
def test_pending_legacy_rejection_accepts_only_the_matching_new_signature(
    plan, quality, monkeypatch, owner_first
):
    """A release started before the upgrade keeps the first sign-off byte for byte."""
    owner = plan.version.system.owner
    write = signoffs.sign
    migration = import_module("labeval.migrations.0006_signing")
    # A transaction-scoped copy of the old function, with the trigger still attached.
    with connection.cursor() as cursor:
        cursor.execute(migration.REVERSE)

    def legacy(**kwargs):
        for name in ("kind", "record_revision", "contributors", "proof"):
            kwargs.pop(name)
        kwargs["meaning"] = "reviewed"
        return write(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(signoffs, "sign", legacy)
        pending = (
            start(plan, outcome="rejected")
            if owner_first
            else start(plan, quality, "quality", outcome="rejected")
        )
    with connection.cursor() as cursor:
        cursor.execute(migration.FORWARD)
    original = pending.owner_sign_off or pending.quality_sign_off
    assert original.version == 1 and original.meaning == "reviewed"
    assert release.decision_holds(pending)
    record = signoffs.signed(original)["record"]
    other = quality if owner_first else owner
    second = signature(plan, other, pending.pending_capacity, pending)
    link = "quality_sign_off" if owner_first else "owner_sign_off"
    for meaning, revision in [
        ("reviewed", pending.revision + 1),
        ("rejected", pending.revision),
    ]:
        with pytest.raises(DatabaseError, match="Both signatures"), transaction.atomic():
            unrelated = write(
                signer=other,
                record_type=release.RECORD_TYPE,
                record_id=plan.version_id,
                facts=record,
                meaning=meaning,
                kind="eval_release",
                record_revision=revision,
                contributors=set(),
            )
            plan.version.decisions.update(**{link: unrelated})
    done = release.sign_release(**second)
    signed = getattr(done, link)
    assert done.complete and release.decision_holds(done)
    assert signed.version == 2 and signed.meaning == "rejected"
    assert signed.record_revision == pending.revision + 1
    assert signoffs.signed(signed)["record"] == record
    assert SignOff.objects.get(pk=original.pk).content == original.content
    with pytest.raises(DatabaseError, match="cannot be reversed"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(migration.REVERSE)
    assert plan.version.system.approved is None


def test_independent_release_excludes_contributors_and_the_other_signer(plan, quality):
    run(script(plan))
    SigningPolicy.objects.create(pk=1, independent_kinds=["eval_release"])
    with pytest.raises(ValidationError, match="did not work"):
        start(plan)
    system = plan.version.system
    system.refresh_from_db()
    register.change_owner(
        actor=system.owner,
        pk=system.pk,
        revision=system.revision,
        owner=quality,
        reason="A separate owner will review the release",
    )
    pending = start(plan, quality, "owner")
    with pytest.raises(ValidationError, match="did not work"):
        finish(plan, quality, pending)
    assert not system.approved
    another = person("other-quality", "technical")
    grant(another)
    assert finish(plan, another, pending).complete
