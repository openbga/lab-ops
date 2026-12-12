"""Pages for one version's plans, requirements and approval."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core import signoffs
from core.concurrency import one_reading, reading_account
from core.models import AuditEvent

from . import plan_evidence, plans
from .common import STALE, may_work, read_version, require_worker
from .models import Requirement, RiskLevel, SoftwareVersion
from .plan_forms import PlanApprovalForm, PlanForm, RemoveForm, RequirementForm

LIST_TITLE = "Validation plans"
FORM_METHODS = ["GET", "HEAD", "POST"]


def _crumbs(version, plan=None):
    crumbs = [
        ("Lab eVal", reverse("labeval:system-list")),
        (version.system.name, reverse("labeval:system-detail", args=[version.system_id])),
        (LIST_TITLE, reverse("labeval:plan-list", args=[version.system_id, version.pk])),
    ]
    if plan:
        crumbs.append((str(plan), _detail_url(plan)))
    return crumbs


def _detail_url(plan):
    return reverse("labeval:plan-detail", args=[plan.version.system_id, plan.version_id, plan.pk])


def _open(version):
    return not version.system.is_retired and version.status == SoftwareVersion.Status.VALIDATING


@login_required
@require_safe
def plan_list(request, pk, version_pk):
    with one_reading():
        user = reading_account(request)
        version = read_version(user, pk, version_pk)
        rows = list(plans.plans_for(version))
        for plan in rows:
            plan.intact = plans.approval_holds(plan)
        latest = rows[0] if rows else None
        return render(
            request,
            "labeval/plan_list.html",
            {
                "page_title": LIST_TITLE,
                "crumbs": [*_crumbs(version)[:-1], (LIST_TITLE, None)],
                "version": version,
                "rows": rows,
                "latest": latest,
                "can_start": may_work(user, version.system)
                and _open(version)
                and (not latest or latest.intact),
            },
        )


def _history(plan):
    entries = AuditEvent.objects.filter(
        object_type=plan.version.system._meta.label_lower,
        object_id=str(plan.version.system_id),
        after__plan_id=plan.pk,
        action__in=[
            "labeval.plan_started",
            "labeval.change_validation_started",
            "labeval.plan_approved",
            "labeval.plan_edited",
            "labeval.requirement_added",
            "labeval.requirement_edited",
            "labeval.requirement_removed",
        ],
    ).select_related("actor")
    for entry in entries:
        entry.title = entry.action.split(".")[-1].replace("_", " ").capitalize()
        if entry.action == "labeval.plan_approved" and plan.sign_off_id == entry.after["sign_off"]:
            entry.signature = plan.sign_off
        before = entry.before.get("requirement", {})
        after = entry.after.get("requirement", {})
        if before or after:
            entry.detail = (after or before)["description"]
        if before and after:
            entry.changes = []
            for key, label in (
                ("description", "Requirement"),
                ("risk_level", "Risk level"),
                ("method", "Method"),
                ("rationale", "Reason or test notes"),
                ("evidence", "File checksum"),
            ):
                old, new = before[key], after[key]
                if old == new:
                    continue
                if key == "method":
                    old, new = Requirement.Method(old).label, Requirement.Method(new).label
                if key == "evidence":
                    old, new = (old or {}).get("sha256"), (new or {}).get("sha256")
                entry.changes.append((label, old, new))
        elif entry.action == "labeval.plan_edited":
            entry.changes = [
                ("Testing approach", entry.before["approach"], entry.after["approach"])
            ]
    return entries


@login_required
@require_safe
def plan_detail(request, pk, version_pk, plan_pk):
    with one_reading():
        user = reading_account(request)
        version = read_version(user, pk, version_pk)
        plan = get_object_or_404(plans.plans_for(version), pk=plan_pk)
        current = not version.plans.filter(number__gt=plan.number).exists()
        draft = _open(version) and current and not plan.is_approved
        return render(
            request,
            "labeval/plan_detail.html",
            {
                "page_title": str(plan),
                "crumbs": [*_crumbs(version), (str(plan), None)],
                "version": version,
                "plan": plan,
                "items": plan.requirements.all(),
                "intact": plans.approval_holds(plan),
                "current": current,
                "evidence_hold": plan_evidence.requirement_hold(plan.requirements.all()),
                "can_edit": draft and may_work(user, version.system),
                "can_approve": draft and plans.may_approve(user),
                "has_risk": RiskLevel.objects.filter(is_active=True).exists(),
                "history": _history(plan),
            },
        )


@login_required
@require_safe
def requirement_evidence(request, pk, version_pk, plan_pk, requirement_pk):
    with one_reading():
        version = read_version(reading_account(request), pk, version_pk)
        item = get_object_or_404(
            Requirement.objects.select_related("evidence"),
            plan__version=version,
            plan_id=plan_pk,
            pk=requirement_pk,
            evidence__isnull=False,
        )
        return plan_evidence.download(item.evidence)


def _records(
    user, pk, version_pk, plan_pk=None, requirement_pk=None, *, signing=False, posted=False
):
    version = read_version(user, pk, version_pk)
    if signing:
        plans.require_approver(user)
    else:
        require_worker(user, version.system)
    plan = get_object_or_404(plans.plans_for(version), pk=plan_pk) if plan_pk is not None else None
    item = None
    if requirement_pk is not None:
        item = plan.requirements.filter(pk=requirement_pk).first()
        if item is None:
            # A simultaneous removal must not discard a worker's typed changes. Verify
            # that the missing item belonged here before redisplaying a blocked form.
            if (
                not posted
                or not AuditEvent.objects.filter(
                    object_type=version.system._meta.label_lower,
                    object_id=str(pk),
                    action="labeval.requirement_removed",
                    before__plan_id=plan_pk,
                    before__requirement__id=requirement_pk,
                ).exists()
            ):
                raise Http404
    return version, plan, item


def _blocked(version, plan, *, signing=False):
    if not _open(version):
        return plans.NOT_VALIDATING
    if signing:
        hold = plan_evidence.requirement_hold(plan.requirements.all())
        if plan.is_approved:
            return plans.NEEDS_DRAFT
        return hold if plan.requirements.all() else plans.NEEDS_REQUIREMENT
    return plans.NEEDS_DRAFT if plan and plan.is_approved else ""


def _form_errors(form, exc):
    if hasattr(exc, "error_dict"):
        for field, errors in exc.error_dict.items():
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _draft_form(request, keys, form_type, service, title, submit, success):
    form = None
    posted = request.method == "POST"
    if posted:
        version, plan, item = _records(request.user, **keys, posted=True)
        kwargs = {}
        if form_type is RequirementForm:
            kwargs.update(item=item, editing="requirement_pk" in keys)
        form = form_type(request.POST, request.FILES, **kwargs)
        if form.is_valid() and ("requirement_pk" not in keys or item):
            try:
                result = service(actor=request.user, **keys, **form.cleaned_data)
            except ValidationError as exc:
                _form_errors(form, exc)
            else:
                messages.success(request, success)
                return redirect(_detail_url(plan or result))

    with one_reading():
        version, plan, item = _records(reading_account(request), **keys, posted=posted)
        initial = {"revision": version.system.revision}
        blocked = _blocked(version, plan)
        latest = None
        kwargs = {}
        if form_type is PlanForm:
            latest = plan or plans.latest_plan(version)
            if latest:
                initial["approach"] = latest.approach
                if not plan:
                    title = submit = "Start new revision"
                    if not plans.approval_holds(latest):
                        blocked = "The current plan needs a verifiable approval first."
        if form_type is RequirementForm:
            kwargs.update(item=item, editing="requirement_pk" in keys)
            if not RiskLevel.objects.filter(is_active=True).exists():
                blocked = "A supervisor needs to add an active risk level first."
            if item:
                for name in ("description", "risk_level", "method", "rationale"):
                    initial[name] = getattr(item, name)
        if "requirement_pk" in keys and not item:
            blocked = "This requirement has been removed. Copy your notes before leaving."
        elif posted and form.cleaned_data.get("revision") != version.system.revision:
            blocked = blocked or STALE
        crumbs = _crumbs(version, plan)
        return render(
            request,
            "labeval/plan_form.html",
            {
                "page_title": title,
                "submit_label": submit,
                "destructive": form_type is RemoveForm,
                "cancel_url": crumbs[-1][1],
                "crumbs": [*crumbs, (title, None)],
                "version": version,
                "plan": plan,
                "item": item,
                "latest": latest,
                "blocked": blocked,
                "form": form or form_type(initial=initial, **kwargs),
            },
        )


@login_required
@require_http_methods(FORM_METHODS)
def plan_create(request, **keys):
    return _draft_form(
        request,
        keys,
        PlanForm,
        plans.start_plan,
        "New validation plan",
        "Create plan",
        "Validation plan started.",
    )


@login_required
@require_http_methods(FORM_METHODS)
def plan_edit(request, **keys):
    return _draft_form(
        request,
        keys,
        PlanForm,
        plans.edit_plan,
        "Edit approach",
        "Save changes",
        "Testing approach changed.",
    )


@login_required
@require_http_methods(FORM_METHODS)
def requirement_add(request, **keys):
    return _draft_form(
        request,
        keys,
        RequirementForm,
        plans.add_requirement,
        "Add requirement",
        "Add requirement",
        "Requirement added.",
    )


@login_required
@require_http_methods(FORM_METHODS)
def requirement_edit(request, **keys):
    return _draft_form(
        request,
        keys,
        RequirementForm,
        plans.edit_requirement,
        "Edit requirement",
        "Save changes",
        "Requirement changed.",
    )


@login_required
@require_http_methods(FORM_METHODS)
def requirement_remove(request, **keys):
    return _draft_form(
        request,
        keys,
        RemoveForm,
        plans.remove_requirement,
        "Remove requirement",
        "Remove requirement",
        "Requirement removed.",
    )


@login_required
@require_http_methods(FORM_METHODS)
@PlanApprovalForm.signing_view
def plan_approve(request, **keys):
    form = None
    if request.method == "POST":
        version, plan, _ = _records(request.user, **keys, signing=True)
        form = PlanApprovalForm(request.POST, request=request).bind_history(
            "eval", version.system_id
        )
        if form.check_record(
            blocked=_blocked(version, plan, signing=True),
            revision=version.system.revision,
            digest=plans.signing_key(request.user, plan),
            changed=plans.PLAN_CHANGED,
        ):
            data = form.cleaned_data
            try:
                plans.approve_plan(
                    actor=request.user,
                    **keys,
                    revision=data["expected_revision"],
                    shown=data["shown_digest"],
                    reason=data["reason"],
                    proof=form.proof,
                    request_ref=getattr(request, "request_id", ""),
                )
            except ValidationError as exc:
                _form_errors(form, exc)
            else:
                messages.success(request, "Validation plan approved.")
                return redirect(_detail_url(plan))

    with one_reading():
        user = reading_account(request)
        version, plan, _ = _records(user, **keys, signing=True)
        initial = {
            "expected_revision": version.system.revision,
            "shown_digest": plans.signing_key(user, plan),
        }
        if form is None:
            form = PlanApprovalForm(request=request, initial=initial).bind_history(
                "eval", version.system_id
            )
        else:
            # A refusal redraws the whole plan and requires a fresh password.
            form.refresh_record(version.system_id, initial)
        title = "Approve plan"
        return render(
            request,
            "labeval/plan_approve.html",
            {
                "page_title": title,
                "form": form,
                "cancel_url": _detail_url(plan),
                "crumbs": [*_crumbs(version, plan), (title, None)],
                "version": version,
                "plan": plan,
                "items": plan.requirements.all(),
                "signer": user,
                "roles": signoffs.roles_label(user),
                "blocked": _blocked(version, plan, signing=True),
            },
        )
