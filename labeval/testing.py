"""Record the laboratory's software tests. Evidence is never executed."""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404

from core import history

from . import exceptions
from .common import event, lock_actor, lock_system, lock_version, require_worker, text
from .models import Requirement, SoftwareVersion, TestRun, ValidationTest
from .plan_evidence import evidence_facts, save_files
from .plans import require_approved_plan


def _lock_plan(actor, pk, revision, version_pk, plan_pk):
    actor = lock_actor(actor)
    system = lock_system(pk, revision)
    require_worker(actor, system)
    version = lock_version(system, version_pk)
    if version.status != SoftwareVersion.Status.VALIDATING:
        raise ValidationError("This version is no longer under validation.")
    plan = require_approved_plan(version)
    if plan.pk != plan_pk:
        raise ValidationError("Use the latest approved plan for this version.")
    history.track("eval", system)
    return actor, system, plan


def _test_facts(test):
    return {
        "id": test.pk,
        "title": test.title,
        "kind": test.kind,
        "steps": test.steps,
        "expected": test.expected,
        "scope": test.scope,
        "requirements": [r.pk for r in test.requirements.all()],
        "created_by": test.created_by_id,
        "created_at": test.created_at.isoformat(),
        "source": test.source_id,
    }


def _run_facts(run):
    return {
        "id": run.pk,
        "actual": run.actual,
        "passed": run.passed,
        "ran_by": run.ran_by_id,
        "ran_at": run.ran_at.isoformat(),
        "corrects": run.corrects_id,
        "reason": run.reason,
        "evidence": [evidence_facts(e) for e in run.evidence.all()],
    }


def available_tests(plan):
    """A revision offers earlier definitions to adapt. No results cross plan boundaries."""
    if not plan.source_id:
        return ValidationTest.objects.none()
    # A skipped revision must not strand an earlier failure that still needs a retest.
    # Offer only the newest definition of each test in this version's lineage.
    version = plan.version
    original = version.plans.filter(number=1).values("source_id")
    copied = ValidationTest.objects.filter(plan__version=version, source__isnull=False)
    return (
        ValidationTest.objects.filter(
            Q(plan__version=version, plan__number__lt=plan.number) | Q(plan_id__in=original),
            plan__version__system_id=version.system_id,
            plan__sign_off__isnull=False,
        )
        .exclude(pk__in=copied.values("source_id"))
        .select_related("plan__version")
    )


def matching_requirements(plan, source):
    """Trace copied requirements across intervening revisions in creation order."""
    ids = set(source.requirements.values_list("pk", flat=True))
    copies = Requirement.objects.filter(
        plan__version_id=plan.version_id, source__isnull=False
    ).values_list("pk", "source_id")
    for pk, parent in copies:
        if parent in ids:
            ids.add(pk)
    return list(
        plan.requirements.filter(method=Requirement.Method.TEST, pk__in=ids).values_list(
            "pk", flat=True
        )
    )


@transaction.atomic
@history.change
def add_test(
    *,
    actor,
    pk,
    revision,
    version_pk,
    plan_pk,
    title,
    kind,
    requirements,
    reason="",
    steps="",
    expected="",
    scope="",
    source=None,
):
    actor, system, plan = _lock_plan(actor, pk, revision, version_pk, plan_pk)
    if source is not None:
        source = available_tests(plan).filter(pk=getattr(source, "pk", source)).first()
        if source is None:
            raise ValidationError("Choose an available test from an earlier plan.")
    ids = {getattr(r, "pk", r) for r in requirements}
    selected = list(plan.requirements.filter(method=Requirement.Method.TEST, pk__in=ids))
    if not ids or len(selected) != len(ids):
        raise ValidationError(
            {"requirements": "Choose requirements marked for laboratory testing on this plan."}
        )
    if kind not in ValidationTest.Kind.values:
        raise ValidationError({"kind": "Choose a test type."})
    scripted = kind == ValidationTest.Kind.SCRIPTED
    steps = text(steps, "steps", required=scripted)
    expected = text(expected, "expected", required=scripted)
    scope = text(scope, "scope", required=not scripted)
    if scripted and scope:
        raise ValidationError({"scope": "Leave this blank for a scripted test."})
    if not scripted and (steps or expected):
        raise ValidationError("For an exploratory test, leave steps and expected results blank.")
    test = ValidationTest.objects.create(
        plan=plan,
        source=source,
        title=text(title, "title", 200),
        kind=kind,
        steps=steps,
        expected=expected,
        scope=scope,
        created_by=actor,
        requirement_count=len(selected),
    )
    test.requirements.add(*selected)
    event(
        actor,
        system,
        "labeval.test_added",
        reason=text(reason, "reason"),
        after={"version": version_pk, "plan": plan.pk, "test": _test_facts(test)},
    )
    return test


@transaction.atomic
@history.change
def record_run(
    *,
    actor,
    pk,
    revision,
    version_pk,
    plan_pk,
    test_pk,
    actual,
    passed,
    files=(),
    corrects=None,
    reason="",
):
    actor, system, plan = _lock_plan(actor, pk, revision, version_pk, plan_pk)
    test = get_object_or_404(plan.tests, pk=test_pk)
    if not isinstance(passed, bool):
        raise ValidationError({"passed": "Choose whether the test passed or failed."})
    actual = text(actual, "actual")
    reason = text(reason, "reason")
    if corrects is not None:
        corrects = get_object_or_404(test.runs, pk=getattr(corrects, "pk", corrects))
        if hasattr(corrects, "correction"):
            raise ValidationError("This result has already been corrected. Review its history.")
        exceptions.check_correction(corrects)
    evidence = save_files(actor, files)
    run = TestRun.objects.create(
        test=test,
        actual=actual,
        passed=passed,
        ran_by=actor,
        corrects=corrects,
        reason=reason if corrects is not None else "",
        evidence_count=len(evidence),
    )
    run.evidence.add(*evidence)
    event(
        actor,
        system,
        "labeval.run_corrected" if corrects else "labeval.run_recorded",
        after={"version": version_pk, "plan": plan.pk, "test": test.pk, "run": _run_facts(run)},
        reason=reason,
    )
    return run


@dataclass
class Coverage:
    requirements: list[Requirement]
    tests: list[ValidationTest]
    uncovered: list[Requirement]
    untested: list[ValidationTest]
    failures: list[TestRun]
    waived: list[Requirement]


def coverage(plan):
    """Calculate from a single reading. A later run alone never disposes of a failure."""
    reqs = list(plan.requirements.select_related("risk_level", "evidence"))
    tests = list(
        plan.tests.prefetch_related(
            "requirements", Prefetch("runs", queryset=TestRun.objects.prefetch_related("evidence"))
        )
    )
    covered = {req.pk for test in tests for req in test.requirements.all()}
    runs = [run for test in tests for run in test.runs.all()]
    corrected = {run.corrects_id for run in runs if run.corrects_id}
    excluded = corrected.union(exceptions.resolved_failure_ids(plan))
    return Coverage(
        requirements=reqs,
        tests=tests,
        uncovered=[r for r in reqs if r.method == Requirement.Method.TEST and r.pk not in covered],
        untested=[test for test in tests if not test.runs.all()],
        failures=[r for r in runs if not r.passed and r.pk not in excluded],
        waived=[r for r in reqs if r.method == Requirement.Method.NO_TEST],
    )


def testing_facts(plan):
    """Stable, complete input to a release signature, including superseded results."""
    summary = coverage(plan)
    return {
        "tests": [
            {**_test_facts(t), "runs": [_run_facts(r) for r in t.runs.all()]} for t in summary.tests
        ],
        "uncovered": [r.pk for r in summary.uncovered],
        "untested": [t.pk for t in summary.untested],
        "failures": [r.pk for r in summary.failures],
        "waived": [r.pk for r in summary.waived],
    }
