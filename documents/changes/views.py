"""Manager pages for change control. All mutations recheck the displayed record under lock."""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import CharField, OuterRef, Subquery, Value
from django.db.models.functions import Cast, Coalesce, Concat, Greatest, Length, LPad, NullIf, Trim
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from accounts.models import User
from core import history, modules, signoffs
from core import signing as proofs
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from documents.services import laboratory_today, one_day

from . import origin, selectors, services, signing
from .forms import ApprovalForm, ChangeFilter, CloseForm, PlanForm, WithdrawalForm, session_label
from .models import ChangeState

TITLE = "Change control"
INDEPENDENT = "Choose an approver who did not create or edit this plan."
STALE = "The record changed. Reopen the form and compare the current details before saving."


def _trail(change=None):
    crumbs = [(TITLE, reverse("documents:changes:list"))]
    if change:
        crumbs.append((change.number, reverse("documents:changes:detail", args=[change.pk])))
    return crumbs


def _record(actor, pk):
    return get_object_or_404(
        selectors.records(actor).select_related(
            "approval", "created_by", "closed_by", "withdrawn_by"
        ),
        pk=pk,
    )


def _kind(rows, data):
    if data["kind"]:
        rows = rows.filter(deviation=data["kind"] == "deviation")
    return rows


@transaction.non_atomic_requests
@login_required
@require_safe
def register(request):
    with one_reading():
        rows = selectors.records(reading_account(request))
        key = Cast("pk", CharField())
        approvers = User.objects.filter(pk=OuterRef("approver_id")).annotate(
            name=Coalesce(
                NullIf(Trim(Concat("first_name", Value(" "), "last_name")), Value("")), "username"
            )
        )
        return list_response(
            request,
            queryset=rows.annotate(
                identifier=Concat(
                    Value("CHG-"), LPad(key, Greatest(Value(6), Length(key)), Value("0"))
                ),
                approver_name=Coalesce(
                    "approval__signer_name",
                    Subquery(approvers.values("name")[:1]),
                    output_field=CharField(),
                ),
            ),
            columns={
                "number": "pk",
                "title": "title",
                "kind": "deviation",
                "state": "state",
                "effective_on": "effective_on",
                "approver": "approver_name",
            },
            default_sort="-number",
            form_class=ChangeFilter,
            search_fields=("identifier", "title"),
            filter_fields={"state": "state"},
            refine=_kind,
            template="documents/changes/list.html",
            title=TITLE,
            inline=("state", "kind"),
            placeholder="Number or title",
        )


def _work(actor, change, plan):
    """Show the versions a manager would confirm today, or the frozen evidence after closure."""
    documents = list(plan.documents.select_related("version"))
    topics = plan.training.all()
    training_on = modules.is_enabled("training")
    closed = change.state == ChangeState.CLOSED
    if closed and training_on:
        topics = topics.select_related("evidence__version__document")
        for need in topics:
            need.session_label = session_label(need.evidence)
    intact = not change.approval_id or signing.intact(change)
    blocked = ""
    if change.state == ChangeState.APPROVED:
        versions = {
            version.document_id: version
            for version in selectors.versions(actor).filter(
                document_id__in=[d.document_id for d in documents]
            )
        }
        for item in documents:
            item.current = versions.get(item.document_id)
        if not intact:
            blocked = (
                "The signature does not match this plan. Ask an administrator to check the record."
            )
        elif plan.effective_on > laboratory_today():
            blocked = f"You can close this change from {plan.effective_on}."
        elif any(not item.current for item in documents):
            blocked = (
                "Each affected document needs a version in effect before you can close this change."
            )
        elif topics and not training_on:
            blocked = (
                "Training is off. You need a completed session for each topic to close this change."
            )
        elif topics and not selectors.sessions(actor).exists():
            blocked = "Record the completed training sessions before closing this change."
    return {
        "documents": documents,
        "topics": topics,
        "training_on": training_on,
        "intact": intact,
        "close_blocked": blocked,
    }


@transaction.non_atomic_requests
@login_required
@require_safe
def detail(request, pk):
    with one_reading(), one_day():
        actor = reading_account(request)
        change = _record(actor, pk)
        plan = selectors.current_plan(change)
        source = None
        if change.origin_id and modules.is_enabled("nonconformance"):
            source = origin.visible_origin(actor, change.origin_id)
        approval = None
        unavailable = ""
        if change.state == ChangeState.DRAFT:
            approval = signing.preview(change, actor)
            if not selectors.managers().filter(pk=plan.approver_id).exists():
                unavailable = (
                    "The approver no longer has access. Edit the draft to choose another approver."
                )
            elif approval and not approval["eligible"]:
                unavailable = INDEPENDENT
        return render(
            request,
            "documents/changes/detail.html",
            {
                "page_title": change.number,
                "crumbs": [*_trail(), (change.number, None)],
                "change": change,
                "plan": plan,
                "origin": source,
                "assigned": bool(approval),
                "unavailable": unavailable,
                "history": history.read_history(actor, "change_control", pk).entries,
                **_work(actor, change, plan),
            },
        )


def _saved(request, change, message):
    messages.success(request, message)
    return redirect("documents:changes:detail", pk=change.pk)


def _errors(form, exc):
    for name, errors in getattr(exc, "error_dict", {None: exc.messages}).items():
        for error in errors:
            form.add_error(name if name in form.fields else None, error)


def _render(request, title, submit, form, *, change=None, template="action", **extra):
    crumbs = _trail(change)
    return render(
        request,
        f"documents/changes/{template}.html",
        {
            "page_title": title,
            "submit_label": submit,
            "form": form,
            "change": change,
            "cancel_url": crumbs[-1][1],
            "crumbs": [*crumbs, (title, None)],
            **extra,
        },
    )


def _form(view):
    """Validate outside the write transaction. Redraw a refusal from a fresh authorized snapshot.

    Rebind submitted values against current choices so a closed module cannot leak evidence.
    """

    @transaction.non_atomic_requests
    @login_required
    @require_http_methods(["GET", "HEAD", "POST"])
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        error = None
        if request.method == "POST":
            try:
                response = view(request, *args, saving=True, **kwargs)
            except ValidationError as exc:
                error = exc
            else:
                if response is not None:
                    return response
        with one_reading(), one_day():
            reading_account(request)
            return view(request, *args, saving=False, error=error, **kwargs)

    return wrapped


def _blocked(form, error, revision, field="expected_revision"):
    if error:
        _errors(form, error)
    if form.is_bound and revision and whole_number(form.data.get(field)) != revision:
        return STALE
    return ""


@_form
def draft(request, *, saving, error=None, pk=None, capa_id=None, action_id=None):
    actor = selectors.require_manager(request.user)
    change = plan = source = None
    title = "New change"
    if pk is not None:
        change = _record(actor, pk)
        plan = selectors.current_plan(change)
        title = "Edit draft"
    if action_id is not None:
        title = "Open change record"
        try:
            source = origin.origin_for(
                actor, capa_id, action_id, allow_ineligible=request.method == "POST"
            )
        except ValidationError as exc:
            raise Http404 from exc
    form = PlanForm(
        request.POST if request.method == "POST" else None,
        actor=actor,
        change=change,
        plan=plan,
        origin=source,
    )
    if saving:
        if not form.is_valid():
            return None
        if change:
            services.edit(actor=actor, change=change, **form.cleaned_data)
        else:
            change = services.create(actor=actor, origin=source, **form.cleaned_data)
        return _saved(request, change, "Draft saved.")
    if source:
        blocked = _blocked(form, error, source.capa.revision, "origin_revision")
        if not origin.can_start(source.capa, source):
            blocked = origin.NOT_OPEN
    else:
        blocked = _blocked(form, error, change and change.revision)
        if change and change.state != ChangeState.DRAFT:
            blocked = "Only a draft can be edited."
    extra = {}
    if source:
        extra["cancel_url"] = reverse("nonconformance:capa-detail", args=[capa_id])
    return _render(
        request,
        title,
        "Save draft",
        form,
        change=change,
        template="draft",
        origin=source,
        blocked=blocked,
        **extra,
    )


@_form
def withdraw(request, pk, *, saving, error=None):
    change = _record(request.user, pk)
    form = WithdrawalForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": change.revision},
    )
    if saving:
        if not form.is_valid():
            return None
        services.withdraw(actor=request.user, change=change, **form.cleaned_data)
        return _saved(request, change, "Change withdrawn.")
    blocked = _blocked(form, error, change.revision)
    if change.state not in (ChangeState.DRAFT, ChangeState.APPROVED):
        blocked = "Only a draft or an approved change can be withdrawn."
    return _render(
        request,
        "Withdraw change",
        "Withdraw change",
        form,
        change=change,
        destructive=True,
        blocked=blocked,
    )


@_form
def close(request, pk, *, saving, error=None):
    actor = request.user
    change = _record(actor, pk)
    plan = selectors.current_plan(change)
    work = _work(actor, change, plan)
    blocked = work["close_blocked"]
    if change.state != ChangeState.APPROVED:
        blocked = "Only an approved change can be closed."
    form = CloseForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": change.revision},
        actor=actor,
        documents=work["documents"] if not blocked else [],
        topics=work["topics"] if not blocked else [],
    )
    if saving:
        if blocked or not form.is_valid():
            return None
        services.close(actor=actor, change=change, **form.evidence())
        return _saved(request, change, "Change closed.")
    stale = _blocked(form, error, change.revision)
    if form.is_bound and any(
        whole_number(form.data.get(key)) != form.fields[key].initial
        for key in form.versions.values()
    ):
        stale = "The document evidence changed. Reopen the form to confirm the current versions."
    return _render(
        request,
        "Close change",
        "Close change",
        form,
        change=change,
        plan=plan,
        blocked=blocked or stale,
        **work,
    )


def _sign(request, pk):
    change = _record(request.user, pk)
    preview = signing.preview(change, request.user)
    if preview is None:
        raise PermissionDenied("Only the named approver can sign this draft.")
    form = ApprovalForm(request.POST, request=request).bind_history("change_control", pk)
    if not form.is_valid() or not preview["eligible"]:
        form.refused()
    elif (
        form.cleaned_data["expected_revision"] != change.revision
        or form.cleaned_data["shown_digest"] != preview["digest"]
    ):
        form.refused()
        form.add_error(
            None,
            "The plan or your signing details changed. Review the latest details before signing.",
        )
    elif form.check_signing():
        try:
            signing.approve(
                actor=request.user,
                change=change,
                proof=form.proof,
                request_ref=getattr(request, "request_id", ""),
                expected_revision=form.cleaned_data["expected_revision"],
                shown_digest=form.cleaned_data["shown_digest"],
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            return None
    return form


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def approve(request, pk):
    form = None
    if request.method == "POST":
        try:
            form = _sign(request, pk)
        except Http404:
            proofs.refused(request, ApprovalForm.signing_kind)
            raise
        except PermissionDenied:
            proofs.refused(request, ApprovalForm.signing_kind)
            # An approver reassigned while signing can still read their own reason
            # if they remain a manager. They cannot submit the decision again.
            selectors.require_manager(request.user)
            form = ApprovalForm(request.POST, request=request)
        if form is None:
            messages.success(request, "Change approved.")
            return redirect("documents:changes:detail", pk=pk)
    with one_reading(), one_day():
        actor = reading_account(request)
        change = _record(actor, pk)
        preview = signing.preview(change, actor)
        if preview is None:
            posted = whole_number(request.POST.get("expected_revision"))
            if not posted or posted >= change.revision:
                raise PermissionDenied("Only the named approver can sign this draft.")
            return _render(
                request,
                "Approve change",
                "Approve and sign",
                form,
                template="approve",
                change=change,
                blocked="This draft is no longer awaiting your approval.",
            )
        initial = {"expected_revision": change.revision, "shown_digest": preview["digest"]}
        if form is None:
            form = ApprovalForm(request=request, initial=initial).bind_history("change_control", pk)
        else:
            form.signing_history = history.read_history(
                actor, "change_control", pk, kinds=(form.signing_kind,)
            )
            form.data = form.data.copy()
            for key, value in initial.items():
                form.data[key] = value
            form.data["history_boundary"] = form.signing_history.boundary
        return _render(
            request,
            "Approve change",
            "Approve and sign",
            form,
            template="approve",
            change=change,
            blocked="" if preview["eligible"] else INDEPENDENT,
            facts=preview["facts"],
            plan=selectors.current_plan(change),
            signer=signoffs.name_of(actor),
            roles=signoffs.roles_label(actor),
        )
