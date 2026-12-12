"""Record unexpected results and their disposition without replacing any test run."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404

from core import history

from .common import event, lock_actor, lock_system, lock_version, require_worker, text
from .models import (
    ExceptionResolution,
    SoftwareVersion,
    TestRun,
    ValidationException,
    ValidationTest,
)

Outcome = ExceptionResolution.Outcome


def resolved_failure_ids(plan):
    return ValidationException.objects.filter(
        version_id=plan.version_id, failure__test__plan=plan, resolution__isnull=False
    ).values_list("failure_id", flat=True)


def check_correction(run):
    """A linked result must remain effective for as long as the disposition relies on it."""
    if (
        ValidationException.objects.filter(failure=run).exists()
        or ExceptionResolution.objects.filter(retest=run).exists()
    ):
        raise ValidationError(
            "An exception refers to this result. Keep that record and add a new run."
        )


def failures_without_exception(version):
    return TestRun.objects.filter(
        test__plan__version=version,
        test__plan__sign_off__isnull=False,
        passed=False,
        correction__isnull=True,
        exception__isnull=True,
    ).select_related("test__plan")


def retests(issue):
    """A later passing run on this test or its successor under a revised plan.

    A correction of the original result isn't a retest. A corrected retest counts only
    if the original run in its chain was itself later than the failed run.
    """
    if not issue.failure_id:
        return TestRun.objects.none()
    lineage = {issue.failure.test_id}
    sources = ValidationTest.objects.filter(
        plan__version_id=issue.version_id, pk__gt=issue.failure.test_id
    ).values_list("pk", "source_id")
    for pk, source in sources:
        if source in lineage:
            lineage.add(pk)
    runs = TestRun.objects.filter(test_id__in=lineage)
    origins = {}
    for pk, prior in runs.values_list("pk", "corrects_id"):
        origins[pk] = origins[prior] if prior else pk
    failed = origins[issue.failure_id]
    return runs.filter(
        pk__in=[pk for pk, origin in origins.items() if origin > failed],
        passed=True,
        correction__isnull=True,
    ).select_related("test__plan")


def entry_facts(entry):
    return {
        "id": entry.pk,
        "created_by": entry.created_by_id,
        "created_at": entry.created_at.isoformat(),
    }


def _resolution_facts(result):
    return {
        **entry_facts(result),
        "outcome": result.outcome,
        "correction": result.correction,
        "retest": result.retest_id,
        "retest_note": result.retest_note,
        "reason": result.reason,
        "limits": result.limits,
    }


def issue_facts(issue):
    result = getattr(issue, "resolution", None)
    return {
        **entry_facts(issue),
        "happened": issue.happened,
        "effect": issue.effect,
        "failure": issue.failure_id,
        "resolution": _resolution_facts(result) if result else None,
    }


def exception_facts(version):
    return [issue_facts(issue) for issue in version.exceptions.select_related("resolution")]


def lock_work(actor, pk, revision, version_pk):
    actor = lock_actor(actor)
    system = lock_system(pk, revision)
    require_worker(actor, system)
    version = lock_version(system, version_pk)
    if version.status != SoftwareVersion.Status.VALIDATING:
        raise ValidationError("Only a version under validation can change.")
    history.track("eval", system)
    return actor, version


@transaction.atomic
@history.change
def raise_exception(*, actor, pk, revision, version_pk, happened, effect, failure=None, reason=""):
    actor, version = lock_work(actor, pk, revision, version_pk)
    if failure is not None:
        failure = (
            failures_without_exception(version).filter(pk=getattr(failure, "pk", failure)).first()
        )
        if not failure:
            raise ValidationError(
                {"failure": "Choose a failed run with no exception on this version."}
            )
    issue = ValidationException.objects.create(
        version=version,
        failure=failure,
        happened=text(happened, "happened"),
        effect=text(effect, "effect"),
        created_by=actor,
    )
    event(
        actor,
        version.system,
        "labeval.exception_added",
        reason=text(reason, "reason"),
        after={"version": version.pk, **issue_facts(issue)},
    )
    return issue


@transaction.atomic
@history.change
def resolve_exception(
    *,
    actor,
    pk,
    revision,
    version_pk,
    exception_pk,
    outcome,
    correction="",
    retest=None,
    retest_note="",
    reason="",
    limits="",
):
    actor, version = lock_work(actor, pk, revision, version_pk)
    issue = get_object_or_404(version.exceptions, pk=exception_pk)
    if hasattr(issue, "resolution"):
        raise ValidationError("This exception has already been resolved.")
    if outcome not in Outcome.values:
        raise ValidationError({"outcome": "Choose how you resolved the exception."})
    corrected = outcome == Outcome.CORRECTED
    correction = text(correction, "correction", required=corrected)
    retest_note = text(retest_note, "retest_note", required=corrected and not issue.failure_id)
    reason = text(reason, "reason", required=not corrected)
    limits = text(limits, "limits", required=False)
    if corrected:
        if reason or limits:
            raise ValidationError("Leave the acceptance reason and limits blank for a correction.")
        if issue.failure_id:
            retest = retests(issue).filter(pk=getattr(retest, "pk", retest)).first()
            if retest is None:
                raise ValidationError({"retest": "Choose a later passing run of the failed test."})
        elif retest is not None:
            raise ValidationError("Describe the retest in the note for an unexpected event.")
    elif correction or retest is not None or retest_note:
        raise ValidationError("Leave the correction and retest blank when accepting an exception.")
    result = ExceptionResolution.objects.create(
        exception=issue,
        outcome=outcome,
        correction=correction,
        retest=retest,
        retest_note=retest_note,
        reason=reason,
        limits=limits,
        created_by=actor,
    )
    event(
        actor,
        version.system,
        "labeval.exception_resolved",
        after={"version": version.pk, "exception": issue.pk, **_resolution_facts(result)},
        reason=correction if corrected else reason,
    )
    return result
