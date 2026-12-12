"""Read one version, record its exceptions and readiness, and sign the decision."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from attachments import scanning
from core import signoffs
from core.concurrency import one_reading, reading_account

from . import exceptions, plans, release, testing
from .common import STALE, may_work, read_version, require_worker
from .models import ReadinessAnswer, SoftwareVersion, ValidationEvidence
from .release_forms import AnswerForm, DecisionForm, ExceptionForm, ItemForm, ResolutionForm

TITLE = "Exceptions and release"
FORM_METHODS = ["GET", "HEAD", "POST"]


def _detail(version):
    return reverse("labeval:release-detail", args=[version.system_id, version.pk])


def _page(version, title):
    system = version.system
    crumbs = [
        ("Lab eVal", reverse("labeval:system-list")),
        (system.name, reverse("labeval:system-detail", args=[system.pk])),
    ]
    if title != TITLE:
        crumbs.append((TITLE, _detail(version)))
    return {
        "page_title": title,
        "version": version,
        "system": system,
        "crumbs": [*crumbs, (title, None)],
        "cancel_url": _detail(version),
    }


def _open(version):
    return not version.system.is_retired and version.status == SoftwareVersion.Status.VALIDATING


def _review(version):
    """Retain earlier gaps on screen even while the latest revision is a draft."""
    blocked = ""
    facts = None
    try:
        facts = release.review(version)
        revisions = facts["plans"]
    except ValidationError as exc:
        blocked = exc.messages[0]
        revisions = [
            {**plans.plan_facts(plan), "testing": testing.testing_facts(plan)}
            for plan in plans.plans_for(version)
            if plans.approval_holds(plan)
        ]
    if not _open(version):
        blocked = release.CLOSED
    elif facts:
        evidence = ValidationEvidence.objects.filter(pk__in=release.file_ids(facts))
        for file in scanning.with_scan_state(evidence):
            scan = scanning.state(file)
            if scan.code == "quarantined":
                blocked = (
                    f"{file} is quarantined. {scan.reason} "
                    "Withdraw this version and start a new one with replacement evidence."
                )
                break
            if not scan.available and not blocked:
                blocked = f"{file} is unavailable. {scan.label}"
    rows = []
    issues = list(
        version.exceptions.select_related(
            "created_by",
            "failure__test",
            "resolution__created_by",
            "resolution__retest__test",
        )
    )
    linked = {issue.failure_id: issue for issue in issues if issue.failure_id}
    for plan in revisions:
        tests = plan["testing"]
        rows.append(
            {
                "plan": plan,
                "uncovered": [
                    item for item in plan["requirements"] if item["id"] in tests["uncovered"]
                ],
                "untested": [test for test in tests["tests"] if test["id"] in tests["untested"]],
                "failures": [
                    (test, run, linked.get(run["id"]))
                    for test in tests["tests"]
                    for run in test["runs"]
                    if run["id"] in tests["failures"]
                ],
            }
        )
    items = list(
        version.readiness.select_related("created_by").prefetch_related(
            Prefetch("answers", queryset=ReadinessAnswer.objects.select_related("created_by"))
        )
    )
    return {
        "blocked": blocked,
        "facts": facts,
        "rows": rows,
        "issues": issues,
        "items": items,
        "limits_required": facts and release.requires_limits(facts),
        "gaps": release.gaps(facts) if facts else [],
        "open_failures": sum(len(row["failures"]) for row in rows),
        "open_exceptions": sum(not hasattr(issue, "resolution") for issue in issues),
        "unanswered": sum(not item.answers.all() for item in items),
    }


def _history(version, review):
    history = list(release.decisions(version).order_by("pk"))
    for decision in history:
        decision.signatures = [
            (label, sig)
            for label, sig in (
                ("System owner", decision.owner_sign_off),
                ("Quality", decision.quality_sign_off),
            )
            if sig
        ]
        decision.intact = release.decision_holds(decision)
        decision.last = max(sig.signed_at for _, sig in decision.signatures)
        decision.title = f"Decision {decision.pk} · {decision.get_outcome_display()}"
        if not decision.complete:
            decision.title += " · Incomplete"
    pending = history[-1] if history and not history[-1].complete else None
    if pending and not review["blocked"]:
        try:
            release.confirmation_record(version, review["facts"], pending, pending.pending_capacity)
        except ValidationError as exc:
            return history, None, exc.messages[0]
        return history, pending, ""
    return history, None, ""


@login_required
@require_safe
def release_detail(request, pk, version_pk):
    with one_reading():
        user = reading_account(request)
        version = read_version(user, pk, version_pk)
        review = _review(version)
        history, pending, stale = _history(version, review)
        roles = release.capacities(user, version.system)
        return render(
            request,
            "labeval/release_detail.html",
            {
                **_page(version, TITLE),
                **review,
                "can_work": _open(version) and may_work(user, version.system),
                "can_start": _open(version) and bool(roles),
                "can_confirm": pending and pending.pending_capacity in roles,
                "pending": pending,
                "stale": stale,
                "history": history,
                "toc": [
                    ("decision-heading", "Release decision"),
                    ("coverage-heading", "Coverage"),
                    ("exceptions-heading", "Exceptions"),
                    ("readiness-heading", "Readiness"),
                    ("history-heading", "Decision history"),
                ],
            },
        )


def _errors(form, exc):
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _entry(request, keys, form_class, service, title, success):
    def data(user):
        version = read_version(user, keys["pk"], keys["version_pk"])
        require_worker(user, version.system)
        context = _page(version, title)
        initial = {"revision": version.system.revision}
        options = {}
        if form_class is ExceptionForm:
            options["version"] = version
            initial["failure"] = request.GET.get("failure")
        if "exception_pk" in keys:
            issue = get_object_or_404(version.exceptions, pk=keys["exception_pk"])
            options["issue"] = context["issue"] = issue
            if hasattr(issue, "resolution"):
                context["blocked"] = "This exception has already been resolved."
        if "item_pk" in keys:
            item = get_object_or_404(version.readiness, pk=keys["item_pk"])
            context["item"] = item
            options["prior"] = context["prior"] = item.answers.first()
            if options["prior"]:
                context.update(_page(version, "Correct answer"))
        if not _open(version):
            context["blocked"] = "This version is no longer under validation."
        form = form_class(
            request.POST if request.method == "POST" else None, initial=initial, **options
        )
        return context, form

    error = None
    if request.method == "POST":
        context, form = data(request.user)
        if form.is_valid() and not context.get("blocked"):
            try:
                service(actor=request.user, **keys, **form.cleaned_data)
            except ValidationError as exc:
                error = exc
            else:
                messages.success(request, success)
                return redirect(context["cancel_url"])
    with one_reading():
        context, form = data(reading_account(request))
        if error:
            _errors(form, error)
        if form.is_bound:
            form.is_valid()
            if form.cleaned_data.get("revision") != context["system"].revision:
                if STALE not in form.non_field_errors():
                    form.add_error(None, STALE)
                form.data = form.data.copy()
                form.data["revision"] = context["system"].revision
        return render(request, "labeval/release_form.html", {**context, "form": form})


@login_required
@require_http_methods(FORM_METHODS)
def exception_add(request, **keys):
    return _entry(
        request,
        keys,
        ExceptionForm,
        exceptions.raise_exception,
        "Add exception",
        "Exception recorded.",
    )


@login_required
@require_http_methods(FORM_METHODS)
def exception_resolve(request, **keys):
    return _entry(
        request,
        keys,
        ResolutionForm,
        exceptions.resolve_exception,
        "Resolve exception",
        "Exception resolved.",
    )


@login_required
@require_http_methods(FORM_METHODS)
def readiness_add(request, **keys):
    return _entry(
        request, keys, ItemForm, release.add_item, "Add readiness item", "Readiness item added."
    )


@login_required
@require_http_methods(FORM_METHODS)
def readiness_answer(request, **keys):
    return _entry(
        request,
        keys,
        AnswerForm,
        release.answer_item,
        "Record answer",
        "Readiness answer recorded.",
    )


def _signing(request, user, pk, version_pk, decision_pk):
    version = read_version(user, pk, version_pk)
    roles = release.capacities(user, version.system)
    if not roles:
        raise PermissionDenied
    review = _review(version)
    decision = None
    if decision_pk is not None:
        decision = get_object_or_404(release.decisions(version), pk=decision_pk)
        if decision.pending_capacity and decision.pending_capacity not in roles:
            raise PermissionDenied
        if not review["blocked"]:
            try:
                release.confirmation_record(
                    version, review["facts"], decision, decision.pending_capacity
                )
            except ValidationError as exc:
                review["blocked"] = exc.messages[0]
            else:
                roles = [decision.pending_capacity]
    initial = {"expected_revision": version.system.revision}
    if not review["blocked"]:
        initial["shown_digest"] = release.signing_key(
            user, version, decision, facts=review["facts"]
        )
    form = DecisionForm(
        request.POST if request.method == "POST" else None,
        request=request,
        initial=initial,
        roles=roles,
        decision=decision,
        facts=review["facts"],
    ).bind_history("eval", pk)
    title = "Confirm decision" if decision else "Sign decision"
    return {
        **_page(version, title),
        **review,
        "decision": decision,
        "first": (decision.owner_sign_off or decision.quality_sign_off) if decision else None,
        "form": form,
        "signer": user,
        "roles": signoffs.roles_label(user),
    }


@login_required
@require_http_methods(FORM_METHODS)
@DecisionForm.signing_view
def release_sign(request, pk, version_pk, decision_pk=None):
    error = None
    if request.method == "POST":
        context = _signing(request, request.user, pk, version_pk, decision_pk)
        form = context["form"]
        if form.check_record(
            blocked=context["blocked"],
            revision=form.initial["expected_revision"],
            digest=form.initial.get("shown_digest"),
            changed=release.STALE,
        ):
            data = form.cleaned_data
            try:
                result = release.sign_release(
                    actor=request.user,
                    pk=pk,
                    version_pk=version_pk,
                    revision=data["expected_revision"],
                    decision_pk=decision_pk,
                    capacity=data["capacity"],
                    outcome=data.get("outcome", ""),
                    reason=data.get("reason", ""),
                    limits=data.get("limits", ""),
                    shown=data["shown_digest"],
                    proof=form.proof,
                    request_ref=getattr(request, "request_id", ""),
                )
            except ValidationError as exc:
                error = exc
            else:
                message = (
                    f"Decision signed by both roles. {result.get_outcome_display()}."
                    if result.complete
                    else "Decision signed. The other signature is still needed."
                )
                messages.success(request, message)
                return redirect(context["cancel_url"])
        elif form.errors:
            error = ValidationError(form.errors.as_data())

    with one_reading():
        context = _signing(request, reading_account(request), pk, version_pk, decision_pk)
        form = context["form"]
        if form.is_bound:
            form.is_valid()
            if error and not form.errors:
                _errors(form, error)
            form.data = form.data.copy()
            for name in ("expected_revision", "shown_digest"):
                form.data[name] = form.initial.get(name, "")
            form.data["history_boundary"] = form.signing_history.boundary
        return render(request, "labeval/release_sign.html", context)
