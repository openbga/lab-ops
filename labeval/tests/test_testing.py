"""Approved-plan software checks, their immutable results and evidence."""

import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connections, transaction
from django.http import Http404
from django.urls import reverse

from accounts.models import User
from attachments.inspection import inspect_bytes
from core.models import AuditEvent, LabModule
from labeval import plans, testing
from labeval.models import Requirement, ValidationEvidence, ValidationTest

from .testing_setup import approve, approved

pytestmark = pytest.mark.django_db


def person(name, role):
    actor = User.objects.create_user(
        name, f"{name}@example.invalid", password=secrets.token_urlsafe(24)
    )
    actor.groups.add(Group.objects.get_or_create(name=role)[0])
    return actor


@pytest.fixture
def plan():
    return approved(person("operator", "supervisor"))


def params(plan, **extra):
    system = plan.version.system
    system.refresh_from_db()
    return (
        dict(
            actor=system.owner,
            pk=system.pk,
            revision=system.revision,
            version_pk=plan.version_id,
            plan_pk=plan.pk,
        )
        | extra
    )


def script(plan, **extra):
    return testing.add_test(
        **params(
            plan,
            title="Sunday",
            kind="scripted",
            steps="Print a week",
            expected="Seven days",
            requirements=list(plan.requirements.all()),
            reason="Check each day in a printed week.",
        )
        | extra
    )


def run(test, **extra):
    return testing.record_run(
        **params(
            test.plan,
            test_pk=test.pk,
            actual="Five days",
            passed=False,
            reason="Record the result of the weekly print check.",
        )
        | extra
    )


def url(name, plan, *related):
    return reverse(
        f"labeval:{name}",
        args=[plan.version.system_id, plan.version_id, plan.pk, *[item.pk for item in related]],
    )


def revise(plan):
    args = params(plan)
    args.pop("plan_pk")
    return plans.start_plan(**args, reason="Review weekend shifts")


def test_only_current_signed_plan_and_applicable_requirements(plan, client):
    owner = plan.created_by
    for bad in ({"requirements": []}, {"kind": "other"}, {"expected": ""}, {"scope": "Tuesday"}):
        with pytest.raises(ValidationError):
            script(plan, **bad)
    test = script(plan)
    draft = revise(plan)
    with pytest.raises(ValidationError):
        run(test)
    with pytest.raises(ValidationError):
        script(draft)
    waiver = plans.add_requirement(
        **params(draft),
        description="Draw borders",
        method="no_test",
        risk_level=plan.version.risk_level,
        rationale="Decoration only",
        reason="Record whether borders are part of intended use.",
    )
    evidence = plans.add_requirement(
        **params(draft),
        description="Font choices",
        method="supplier",
        risk_level=plan.version.risk_level,
        rationale="Unchanged",
        evidence=inspect_bytes("notes.txt", b"Arial"),
        reason="Capture the font specified for the printed calendar.",
    )
    current = approve(owner, draft)
    for req in (waiver, evidence, plan.requirements.get()):
        with pytest.raises(ValidationError):
            script(current, requirements=[req])
    summary = testing.coverage(current)
    new = current.requirements.get(method=Requirement.Method.TEST)
    assert summary.uncovered == [new]
    assert summary.waived == [waiver]
    client.force_login(owner)
    assert client.get(url("run-add", plan, test)).status_code == 404
    assert client.get(url("test-detail", plan, test)).status_code == 200
    response = client.get(url("test-add", current), {"source": test.pk})
    assert response.context["form"].initial["requirements"] == [new.pk]
    copy = script(current, requirements=[new], source=test)
    assert copy.source == test
    assert not testing.available_tests(current)
    assert testing.coverage(current).untested == [copy]
    assert plans.approval_holds(current)


def test_coverage_does_not_drop_failures_on_retest_or_rewrite_the_record(plan):
    test = script(plan, kind="exploratory", scope="Print layouts", steps="", expected="")
    first = run(test, files=[inspect_bytes("synthetic.txt", b"5 columns")])
    with pytest.raises(ValidationError):
        run(test, corrects=first, reason="  ")
    retest = run(test, actual="Seven columns", passed=True)
    assert testing.coverage(plan).failures == [first]
    corrected = run(
        test, corrects=first, reason="Read the wrong sheet", actual="Seven", passed=True
    )
    assert not testing.coverage(plan).failures
    with pytest.raises(ValidationError):
        run(test, corrects=first, reason="Duplicate")
    with pytest.raises(Http404):
        run(script(plan), corrects=retest, reason="Wrong test")
    facts = testing.testing_facts(plan)
    original, _, correction = facts["tests"][0]["runs"]
    assert original["actual"] == "Five days" and not original["passed"]
    assert correction["corrects"] == first.pk and correction["id"] == corrected.pk
    assert correction["reason"] == "Read the wrong sheet"
    assert original["evidence"][0]["sha256"] == first.evidence.get().sha256
    assert "synthetic.txt" not in str(facts)
    event = AuditEvent.objects.get(action="labeval.run_corrected")
    assert event.actor == plan.created_by and event.reason == corrected.reason


def test_inspection_and_audit_rollback(plan, monkeypatch):
    test = script(plan)
    item = inspect_bytes("export.txt", b"synthetic data")
    with pytest.raises(ValidationError):
        run(test, files=[replace(item, data=b"<html>")])

    def fail(*args, **kwargs):
        raise RuntimeError

    monkeypatch.setattr(testing, "event", fail)
    with pytest.raises(RuntimeError):
        run(test, files=[item])
    assert not test.runs.exists()
    assert not ValidationEvidence.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_database_freezes_test_run_and_complete_links(plan):
    test = script(plan)
    first = run(test, files=[inspect_bytes("output.txt", b"One")])
    second = run(test)
    with pytest.raises(DatabaseError), transaction.atomic():
        test.runs.update(passed=True)
    with pytest.raises(DatabaseError), transaction.atomic():
        ValidationTest.objects.filter(pk=test.pk).update(title="Different")
    with pytest.raises(DatabaseError), transaction.atomic():
        first.evidence.clear()
    with pytest.raises(DatabaseError), transaction.atomic():
        second.evidence.add(first.evidence.get())
    with pytest.raises(DatabaseError), transaction.atomic():
        test.requirements.clear()


def test_role_module_relationships_and_stale_inputs(client, plan):
    test = script(plan)
    first = run(test, files=[inspect_bytes("synthetic.txt", b"5 days")])
    second = run(test)
    evidence = first.evidence.get()
    worker = person("reader", "technical")
    client.force_login(worker)
    download = url("run-evidence", plan, test, first, evidence)
    assert client.get(download).status_code == 200
    assert client.get(url("run-evidence", plan, test, second, evidence)).status_code == 404
    assert client.get(url("run-add", plan, test)).status_code == 403
    with pytest.raises(PermissionDenied):
        run(test, actor=worker)
    client.force_login(plan.created_by)
    add = url("run-add", plan, test)
    data = dict(
        revision=params(plan)["revision"],
        actual="Draft retained",
        passed="pass",
        reason="Retest the weekly layout.",
    )
    bad = client.post(add, data | {"files": SimpleUploadedFile("fake.png", b"invalid")})
    assert bad.context["form"].errors["files"]
    run(test)
    stale = client.post(add, data)
    assert b"Draft retained" in stale.content and b"system changed" in stale.content
    assert test.runs.count() == 3
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    assert client.get(download).status_code == 404
    with pytest.raises(Http404):
        run(test)


@pytest.mark.django_db(transaction=True)
def test_simultaneous_corrections_cannot_fork_history(plan):
    test = script(plan)
    first = run(test)
    args = params(plan, test_pk=test.pk, passed=True, actual="Seven", corrects=first, reason="Typo")
    gate = Barrier(2)

    def submit():
        try:
            gate.wait(timeout=10)
            testing.record_run(**args)
            return "saved"
        except ValidationError:
            return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert sorted(results) == ["saved", "stale"]
    assert test.runs.count() == 2


def test_retest_after_skipped_revision_resolves_only_the_linked_failure(plan, client):
    from labeval import exceptions

    def exception_args():
        args = params(plan)
        args.pop("plan_pk")
        return args

    original = script(plan)
    failure = run(original)
    issue = exceptions.raise_exception(
        **exception_args(),
        failure=failure,
        happened="Missing column",
        effect="Incomplete week",
        reason="Track the missing column through remediation.",
    )
    with pytest.raises(ValidationError, match="exception"):
        run(original, corrects=failure, reason="Original already linked")
    actor = plan.created_by
    prior = approve(actor, revise(plan))
    current = approve(actor, revise(prior))
    client.force_login(actor)
    assert b"Earlier tests" in client.get(url("coverage", current)).content
    assert testing.matching_requirements(current, original) == [current.requirements.get().pk]
    repeated = script(current, source=original)
    retest = run(repeated, passed=True, actual="Seven days")
    assert testing.coverage(plan).failures == [failure]
    exceptions.resolve_exception(
        **exception_args(),
        exception_pk=issue.pk,
        outcome="corrected",
        correction="Include all days",
        retest=retest,
    )
    assert not testing.coverage(plan).failures
    with pytest.raises(ValidationError, match="exception"):
        run(repeated, corrects=retest, reason="Retest already linked")
    stale = client.post(
        url("run-add", plan, original),
        dict(
            revision=params(plan)["revision"],
            actual="Keep this text",
            passed="pass",
            reason="Record a follow-up print check.",
        ),
    )
    assert b"Keep this text" in stale.content and stale.context["blocked"]
