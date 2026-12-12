"""Staff register for inspection and accreditation visits under the internal audits switch."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import CharField, Count, OuterRef, Prefetch, Q, Subquery, Value
from django.db.models.functions import Cast, Coalesce, Concat, Greatest, Length, LPad
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from accounts import kept
from core import modules
from core.lists import list_response
from core.models import AuditEvent
from desk.permissions import is_supervisor
from locations import quality
from nonconformance.views import _drawn_in_reading, _errors, _form_response, _still_staff

from . import assessment_links, assessment_selectors, assessment_services, services
from .assessment_forms import (
    AssessmentFilter,
    AssessmentForm,
    CompleteFindingForm,
    EditAssessmentForm,
    ExternalFindingForm,
    RemoveLinkForm,
    WithdrawFindingForm,
)
from .forms import OpenCapaForm, OpenNonconformanceForm
from .models import ExternalAssessment, ExternalFindingLink

LIST_TITLE = "External assessments"
FORM_TEMPLATE = "internal_audits/assessment_form.html"
MANAGE = "Supervisors and staff who can conduct internal audits manage external assessments."
CLOSED_FINDING = "This finding is no longer open."
REMOVED_LINK = "This link has already been removed."
COLUMNS = {
    "number": "pk",
    "body": "body",
    "kind": "kind",
    "laboratory": "laboratory_name",
    "visited_on": "visited_on",
    "open_findings": "open_count",
    "last_change": "last_change",
}
form_methods = require_http_methods(["GET", "HEAD", "POST"])


def _list_url():
    return reverse("internal_audits:assessment-list")


def _detail_url(assessment):
    return reverse("internal_audits:assessment-detail", args=[assessment.pk])


def _anchor_url(assessment, finding):
    return f"{_detail_url(assessment)}#finding-{finding.pk}"


def _assessment(user, pk):
    return get_object_or_404(
        assessment_selectors.staff_assessments(user).select_related("created_by", "laboratory"),
        pk=pk,
    )


def _assessment_and_finding(user, pk, finding_pk):
    assessment = _assessment(user, pk)
    finding = get_object_or_404(
        assessment_selectors.staff_findings(user).select_related("owner"),
        assessment=assessment,
        pk=finding_pk,
    )
    return assessment, finding


def _events(record_id, *, nc_on):
    events = AuditEvent.objects.filter(
        object_type=ExternalAssessment._meta.label_lower,
        object_id=record_id,
        action__startswith="external_assessment.",
    )
    if not nc_on:
        events = events.exclude(action__in=assessment_services.LINK_EVENTS)
    return events.order_by("-occurred_at", "-pk")


def _refine(rows, cleaned):
    rows = quality.filter_laboratory(rows, cleaned.get("laboratory"))
    if cleaned.get("show") == "open":
        return rows.filter(open_count__gt=0)
    if cleaned.get("show") == "overdue":
        return rows.filter(overdue_count__gt=0)
    return rows


@login_required
@require_safe
@_drawn_in_reading
def assessment_list(request):
    user = request.user
    today = services.laboratory_today()
    nc_on = modules.enabled_for(request, services.NC_MODULE)
    open_findings = Q(findings__completed_at__isnull=True, findings__withdrawn_at__isnull=True)
    pk_text = Cast("pk", CharField())
    recorded_events = _events(Cast(OuterRef("pk"), CharField()), nc_on=nc_on)
    rows = (
        assessment_selectors.staff_assessments(user)
        .select_related("laboratory")
        .annotate(
            search_number=Concat(
                Value("EXT-"), LPad(pk_text, Greatest(Value(6), Length(pk_text)), Value("0"))
            ),
            laboratory_name=Coalesce("laboratory__name", Value(quality.WHOLE)),
            open_count=Count("findings", filter=open_findings),
            overdue_count=Count("findings", filter=open_findings & Q(findings__due_on__lt=today)),
            last_change=Coalesce(
                Subquery(recorded_events.values("occurred_at")[:1]),
                "created_at",
            ),
        )
    )
    return list_response(
        request,
        queryset=rows,
        columns=COLUMNS,
        default_sort="-visited_on",
        form_class=AssessmentFilter,
        search_fields=("search_number", "body"),
        filter_fields={"kind": "kind"},
        refine=_refine,
        template="internal_audits/assessment_list.html",
        title=LIST_TITLE,
        inline=("show", "kind", "laboratory"),
        placeholder="Assessment number or assessing body",
        extra={"can_manage": assessment_services.can_manage(user)},
    )


@login_required
@require_safe
@_drawn_in_reading
def assessment_detail(request, pk):
    user = request.user
    assessment = _assessment(user, pk)
    nc_on = modules.enabled_for(request, services.NC_MODULE)
    findings = (
        assessment_selectors.staff_findings(user)
        .filter(assessment=assessment)
        .select_related("owner", "created_by", "completed_by", "withdrawn_by")
        .order_by("pk")
    )
    if nc_on:
        links = ExternalFindingLink.objects.select_related(
            "nonconformance", "capa", "added_by", "removed_by"
        ).order_by("removed_at", "added_at", "pk")
        findings = findings.prefetch_related(
            Prefetch("links", queryset=links, to_attr="shown_links")
        )
    today = services.laboratory_today()
    findings = list(findings)
    overdue_count = sum(row.is_open and row.due_on < today for row in findings)
    open_count = sum(row.is_open for row in findings)
    events = list(_events(str(pk), nc_on=nc_on).select_related("actor"))
    return render(
        request,
        "internal_audits/assessment_detail.html",
        {
            "page_title": assessment.number,
            "crumbs": [(LIST_TITLE, _list_url()), (assessment.number, None)],
            "assessment": assessment,
            "findings": findings,
            "open_count": open_count,
            "overdue_count": overdue_count,
            "can_manage": assessment_services.can_manage(user),
            "can_open_capa": is_supervisor(user),
            "nc_on": nc_on,
            "today": today,
            "last_change": events[0] if events else None,
            "events": events,
        },
    )


def _form_data(request):
    return request.POST if request.method == "POST" else None


def _revision(assessment):
    return {"expected_revision": assessment.revision}


def _form(
    request,
    assessment,
    form,
    *,
    action,
    title,
    apply,
    success,
    finding=None,
    link_context=None,
    submit_label=None,
    allowed=None,
    refusal=MANAGE,
    **kwargs,
):
    # A fragment-only redirect from a dialog does not reload the assessment after a save.
    url = _detail_url(assessment)
    cancel_url = _anchor_url(assessment, finding) if finding else url
    key = ["ext", str(assessment.pk)]
    if finding is not None:
        key.append(str(finding.pk))
    if link_context:
        key.append(str(link_context["link"].pk))

    def extra():
        return {
            "assessment": assessment,
            "finding": finding,
            "cancel_url": cancel_url,
            "crumbs": [(LIST_TITLE, _list_url()), (assessment.number, url), (title, None)],
            **(link_context or {}),
        }

    return _form_response(
        request,
        assessment,
        form,
        title=title,
        submit_label=submit_label or title,
        apply=apply,
        success=success,
        template=FORM_TEMPLATE,
        url=url,
        stale=assessment_services.STALE,
        extra=extra,
        keep="-".join([*key, action]),
        allowed=assessment_services.can_manage(request.user) if allowed is None else allowed,
        refusal=refusal,
        **kwargs,
    )


@login_required
@form_methods
@_drawn_in_reading
def assessment_create(request):
    user = request.user
    assessment_selectors.staff_assessments(user)
    if not assessment_services.can_manage(user):
        raise PermissionDenied(MANAGE)
    form = AssessmentForm(_form_data(request))
    if request.method == "POST" and form.is_valid():
        try:
            assessment = assessment_services.create_assessment(actor=user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied:
            if not _still_staff(user):
                raise
            form.add_error(None, MANAGE)
        else:
            messages.success(request, "External assessment created.")
            return redirect(_detail_url(assessment))
    title = "New external assessment"
    return render(
        request,
        FORM_TEMPLATE,
        {
            "form": form,
            "page_title": title,
            "submit_label": "Create assessment",
            "cancel_url": _list_url(),
            "crumbs": [(LIST_TITLE, _list_url()), (title, None)],
            "kept": kept.prepare(request, form, "ext-new"),
        },
    )


@login_required
@form_methods
@_drawn_in_reading
def assessment_edit(request, pk):
    assessment = _assessment(request.user, pk)
    form = EditAssessmentForm(
        _form_data(request),
        initial={
            **_revision(assessment),
            "kind": assessment.kind,
            "body": assessment.body,
            "visited_on": assessment.visited_on,
            "laboratory": assessment.laboratory_id,
        },
    )
    return _form(
        request,
        assessment,
        form,
        action="edit",
        title="Edit external assessment",
        submit_label="Save changes",
        apply=lambda data: assessment_services.update_assessment(
            actor=request.user, assessment=assessment, **data
        ),
        success="External assessment updated.",
    )


@login_required
@form_methods
@_drawn_in_reading
def finding_add(request, pk):
    assessment = _assessment(request.user, pk)
    form = ExternalFindingForm(_form_data(request), initial=_revision(assessment))
    return _form(
        request,
        assessment,
        form,
        action="add",
        title="Add finding",
        apply=lambda data: assessment_services.add_finding(
            actor=request.user, assessment=assessment, **data
        ),
        success="Finding added.",
    )


@login_required
@form_methods
@_drawn_in_reading
def finding_edit(request, pk, finding_pk):
    assessment, finding = _assessment_and_finding(request.user, pk, finding_pk)
    form = ExternalFindingForm(
        _form_data(request),
        initial={
            **_revision(assessment),
            "reference": finding.reference,
            "statement": finding.statement,
            "due_on": finding.due_on,
            "owner": finding.owner_id,
            "plan": finding.plan,
        },
    )
    return _finding_form(
        request,
        assessment,
        finding,
        form,
        action="edit",
        title="Edit finding",
        submit_label="Save changes",
        change=assessment_services.update_finding,
        success="Finding updated.",
    )


def _finding_form(request, assessment, finding, form, *, change, **kwargs):
    return _form(
        request,
        assessment,
        form,
        finding=finding,
        apply=lambda data: change(
            actor=request.user, assessment=assessment, finding=finding, **data
        ),
        unavailable="" if finding.is_open else CLOSED_FINDING,
        **kwargs,
    )


@login_required
@form_methods
@_drawn_in_reading
def finding_complete(request, pk, finding_pk):
    assessment, finding = _assessment_and_finding(request.user, pk, finding_pk)
    return _finding_form(
        request,
        assessment,
        finding,
        CompleteFindingForm(_form_data(request), initial=_revision(assessment)),
        action="complete",
        title="Complete finding",
        change=assessment_services.complete_finding,
        success="Finding completed.",
    )


@login_required
@form_methods
@_drawn_in_reading
def finding_withdraw(request, pk, finding_pk):
    assessment, finding = _assessment_and_finding(request.user, pk, finding_pk)
    return _finding_form(
        request,
        assessment,
        finding,
        WithdrawFindingForm(_form_data(request), initial=_revision(assessment)),
        action="withdraw",
        title="Withdraw finding",
        change=assessment_services.withdraw_finding,
        success="Finding withdrawn.",
        destructive=True,
        notes=["The finding and the reason stay on the assessment."],
    )


def _linked_form(
    request, assessment, finding, form, *, action, title, change, route, notes, **kwargs
):
    def apply(data):
        if "laboratory" not in request.POST:
            data = {**data, "laboratory": quality.UNCHANGED}
        record = change(actor=request.user, assessment=assessment, finding=finding, **data)
        return reverse(route, args=[record.pk])

    return _form(
        request,
        assessment,
        form,
        title=title,
        finding=finding,
        action=action,
        apply=apply,
        unavailable="" if finding.is_open else CLOSED_FINDING,
        notes=[notes],
        **kwargs,
    )


def _require_nc_module(request):
    if not modules.enabled_for(request, services.NC_MODULE):
        raise Http404


@login_required
@form_methods
@_drawn_in_reading
def finding_nonconformance(request, pk, finding_pk):
    _require_nc_module(request)
    assessment, finding = _assessment_and_finding(request.user, pk, finding_pk)
    form = OpenNonconformanceForm(
        _form_data(request),
        can_choose_owner=is_supervisor(request.user),
        initial={
            **_revision(assessment),
            "title": f"Finding {finding.number}",
            "laboratory": quality.active_laboratory(assessment),
        },
    )
    return _linked_form(
        request,
        assessment,
        finding,
        form,
        action="nonconformance",
        title="Raise nonconformance",
        change=assessment_links.open_nonconformance,
        route="nonconformance:detail",
        success="Nonconformance raised and linked to the finding.",
        notes="The new nonconformance uses the source External assessment.",
    )


@login_required
@form_methods
@_drawn_in_reading
def finding_capa(request, pk, finding_pk):
    _require_nc_module(request)
    user = request.user
    assessment, finding = _assessment_and_finding(user, pk, finding_pk)
    form = OpenCapaForm(
        _form_data(request),
        initial={
            **_revision(assessment),
            "title": f"Finding {finding.number}",
            "laboratory": quality.active_laboratory(assessment),
        },
    )
    return _linked_form(
        request,
        assessment,
        finding,
        form,
        action="capa",
        title="Start CAPA",
        change=assessment_links.open_capa,
        route="nonconformance:capa-detail",
        success="CAPA started and linked to the finding.",
        allowed=assessment_services.can_manage(user) and is_supervisor(user),
        refusal="A supervisor opens a CAPA.",
        notes="The new CAPA uses the origin Audit finding.",
    )


@login_required
@form_methods
@_drawn_in_reading
def link_remove(request, pk, finding_pk, link_pk):
    _require_nc_module(request)
    assessment, finding = _assessment_and_finding(request.user, pk, finding_pk)
    link = get_object_or_404(
        ExternalFindingLink.objects.select_related("nonconformance", "capa"),
        finding=finding,
        pk=link_pk,
    )
    form = RemoveLinkForm(_form_data(request), initial=_revision(assessment))
    link_context = {"link": link}

    def apply(data):
        try:
            assessment_links.remove_link(
                actor=request.user, assessment=assessment, finding=finding, link=link, **data
            )
        except ValidationError as error:
            if error.messages == [services.NC_OFF]:
                link_context.clear()
            raise

    return _form(
        request,
        assessment,
        form,
        action="remove-link",
        title="Remove link",
        finding=finding,
        link_context=link_context,
        apply=apply,
        unavailable=REMOVED_LINK if link.removed_at else "",
        destructive=True,
        success="Link removed.",
        notes=["The record remains in use. The removal reason stays in the assessment's history."],
    )
