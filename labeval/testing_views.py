"""Plan coverage, laboratory-reported software results and their evidence."""

from collections import defaultdict

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from attachments import scanning
from core.concurrency import one_reading, reading_account

from . import exceptions, plan_evidence, plans, testing
from .common import STALE, may_work, read_version, require_worker
from .models import Requirement, SoftwareVersion
from .testing_forms import CorrectionForm, RunForm, TestForm


def _context(request, pk, version_pk, plan_pk, test_pk=None):
    user = reading_account(request)
    version = read_version(user, pk, version_pk)
    system = version.system
    plan = get_object_or_404(plans.plans_for(version), pk=plan_pk)
    if not plans.approval_holds(plan):
        raise Http404
    current = (
        not system.is_retired
        and version.status == SoftwareVersion.Status.VALIDATING
        and not version.plans.filter(number__gt=plan.number).exists()
    )
    args = [pk, version_pk, plan_pk]
    crumbs = [
        ("Lab eVal", reverse("labeval:system-list")),
        (system.name, reverse("labeval:system-detail", args=[pk])),
        ("Validation plans", reverse("labeval:plan-list", args=args[:2])),
        (str(plan), reverse("labeval:plan-detail", args=args)),
    ]
    test = None
    if test_pk is not None:
        test = get_object_or_404(plan.tests.select_related("source__plan"), pk=test_pk)
        crumbs.append(("Coverage", reverse("labeval:coverage", args=args)))
    return {
        "system": system,
        "version": version,
        "plan": plan,
        "test": test,
        "crumbs": crumbs,
        "current": current,
        "can_work": current and may_work(user, system),
    }


@login_required
@require_safe
def coverage(request, pk, version_pk, plan_pk):
    with one_reading():
        context = _context(request, pk, version_pk, plan_pk)
        plan = context["plan"]
        summary = testing.coverage(plan)
        plan_evidence.requirement_hold(summary.requirements)
        failures = defaultdict(list)
        linked = defaultdict(list)
        for run in summary.failures:
            failures[run.test_id].append(run)
        for test in summary.tests:
            test.failures = failures[test.pk]
            for req in test.requirements.all():
                linked[req.pk].append(test)
        for req in summary.requirements:
            req.tests = linked[req.pk]
        can_add = context["can_work"] and any(
            req.method == Requirement.Method.TEST for req in summary.requirements
        )
        sources = list(testing.available_tests(plan)) if can_add else []
        toc = [
            ("summary-heading", "Coverage summary"),
            ("requirements-heading", "Requirements"),
            ("tests-heading", "Tests"),
            ("earlier-heading", "Earlier tests"),
        ]
        context["crumbs"].append(("Coverage", None))
        return render(
            request,
            "labeval/coverage.html",
            {
                **context,
                "page_title": "Coverage",
                "summary": summary,
                "can_add": can_add,
                "sources": sources,
                "toc": toc if sources else [],
            },
        )


@login_required
@require_safe
def test_detail(request, pk, version_pk, plan_pk, test_pk):
    with one_reading():
        context = _context(request, pk, version_pk, plan_pk, test_pk)
        test = context["test"]
        runs = list(test.runs.select_related("ran_by", "correction").prefetch_related("evidence"))
        scanning.preload(file for run in runs for file in run.evidence.all())
        resolved = set(exceptions.resolved_failure_ids(context["plan"]))
        failures = []
        for run in runs:
            run.heading = f"Run {run.pk} · {run.outcome}"
            if run.corrects_id:
                run.heading += f" · Corrects run {run.corrects_id}"
            if hasattr(run, "correction"):
                run.heading += f" · Corrected by run {run.correction.pk}"
            elif not run.passed and run.pk not in resolved:
                failures.append(run.pk)
                run.heading += " · Open failure"
        context["crumbs"].append((test.title, None))
        return render(
            request,
            "labeval/test_detail.html",
            {
                **context,
                "page_title": test.title,
                "runs": runs,
                "failures": failures,
            },
        )


@login_required
@require_safe
def run_evidence(request, pk, version_pk, plan_pk, test_pk, run_pk, evidence_pk):
    with one_reading():
        context = _context(request, pk, version_pk, plan_pk, test_pk)
        run = get_object_or_404(context["test"].runs, pk=run_pk)
        return plan_evidence.download(get_object_or_404(run.evidence, pk=evidence_pk))


def _form_context(request, params, run_pk):
    context = _context(request, **params)
    require_worker(request.user, context["system"])
    test = context["test"]
    blocked = not context["current"]
    if run_pk is not None:
        original = get_object_or_404(test.runs.select_related("correction"), pk=run_pk)
        context["original"] = original
        blocked = blocked or hasattr(original, "correction")
    if blocked and request.method != "POST":
        raise Http404
    context["blocked"] = blocked
    name = "test-detail" if test else "coverage"
    cancel_url = reverse("labeval:" + name, kwargs=params)
    context["crumbs"].append((test.title if test else "Coverage", cancel_url))
    title = "Add test" if not test else "Correct result" if run_pk else "Record run"
    context["crumbs"].append((title, None))
    return {**context, "page_title": title, "cancel_url": cancel_url}


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def testing_form(request, run_pk=None, **params):
    post = request.method == "POST"
    with one_reading():
        context = _form_context(request, params, run_pk)
        initial = {"revision": context["system"].revision}
        if context["test"]:
            cls = CorrectionForm if run_pk else RunForm
            if run_pk:
                original = context["original"]
                initial.update(actual=original.actual, passed="pass" if original.passed else "fail")
            form = cls(
                request.POST if post else None, request.FILES if post else None, initial=initial
            )
        else:
            source = None
            if not post and "source" in request.GET:
                value = request.GET["source"]
                if not value.isdecimal() or len(value) > 18:
                    raise Http404
                source = get_object_or_404(testing.available_tests(context["plan"]), pk=value)
            form = TestForm(
                request.POST if post else None, initial=initial, plan=context["plan"], source=source
            )
        if post and (
            context["blocked"] or request.POST.get("revision") != str(initial["revision"])
        ):
            context["blocked"] = True
            form.add_error(None, STALE)
        if not post or not form.is_valid():
            return render(request, "labeval/testing_form.html", {**context, "form": form})
    try:
        if context["test"]:
            testing.record_run(actor=request.user, **params, **form.cleaned_data, corrects=run_pk)
        else:
            test = testing.add_test(actor=request.user, **params, **form.cleaned_data)
            params["test_pk"] = test.pk
    except ValidationError as exc:
        if hasattr(exc, "error_dict"):
            for name, errors in exc.error_dict.items():
                form.add_error(name if name in form.fields else None, errors)
        else:
            form.add_error(None, exc)
        with one_reading():
            context = _form_context(request, params, run_pk)
            context["blocked"] |= context["system"].revision != initial["revision"]
            return render(request, "labeval/testing_form.html", {**context, "form": form})
    messages.success(request, "Test added." if not context["test"] else "Result recorded.")
    return redirect("labeval:test-detail", **params)
