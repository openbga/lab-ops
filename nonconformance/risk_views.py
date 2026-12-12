"""Staff register of service risks and dated reviews."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts import kept
from core import history
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from desk.permissions import is_supervisor

from . import risks, selectors
from .risk_forms import ReviewForm, RiskFilter, RiskForm
from .views import _drawn_in_reading, _errors, _form_response

TITLE = "Service risks"
FORM = "nonconformance/risk_form.html"


def _detail_url(risk):
    return reverse("nonconformance:risk-detail", args=[risk.pk])


def _crumbs(title, risk=None):
    crumbs = [(TITLE, reverse("nonconformance:risk-list"))]
    if risk:
        crumbs.append((risk.number, _detail_url(risk)))
    return [*crumbs, (title, None)]


@login_required
@require_GET
def risk_list(request):
    def refine(rows, data):
        if data["status"]:
            rows = rows.filter(review_on__isnull=data["status"] == "retired")
        if data["assignment"] == "mine":
            rows = rows.filter(owner=user)
        if query := data["q"]:
            number = whole_number(query.upper().removeprefix("RISK-"))
            rows = rows.filter(
                Q(description__icontains=query) | Q(action__icontains=query) | Q(pk=number)
            )
        return rows

    with one_reading():
        user = reading_account(request)
        rows = risks.staff_risks(user).select_related("owner")
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "pk",
                "description": "description",
                "owner": "owner__username",
                "review_on": "review_on",
            },
            default_sort="review_on",
            form_class=RiskFilter,
            search_fields=(),
            filter_fields={},
            refine=refine,
            title=TITLE,
            template="nonconformance/risk_list.html",
            inline=("status", "assignment"),
            placeholder="Risk, action or number",
            extra={
                "today": selectors.laboratory_today(),
                "create_url": reverse("nonconformance:risk-create") if is_supervisor(user) else "",
            },
        )


@login_required
@require_GET
def risk_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        rows = risks.staff_risks(user).select_related("owner", "created_by", "capa")
        risk = get_object_or_404(rows, pk=pk)
        return render(
            request,
            "nonconformance/risk_detail.html",
            {
                "page_title": risk.number,
                "risk": risk,
                "can_review": risks.can_review(user, risk),
                "today": selectors.laboratory_today(),
                "reviews": risk.reviews.select_related("reviewed_by", "capa"),
                "history": history.read_history(user, risks.FAMILY, pk),
            },
        )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def risk_create(request):
    user = risks.current_staff(request.user)
    risks.require_supervisor(user)
    title = "New service risk"
    form = RiskForm(request.POST if request.method == "POST" else None, actor=user)
    if request.method == "POST" and form.is_valid():
        try:
            risk = risks.register_risk(actor=user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Service risk registered.")
            return redirect(_detail_url(risk))
    return render(
        request,
        FORM,
        {
            "page_title": title,
            "submit_label": "Register risk",
            "form": form,
            "kept": kept.prepare(request, form, "service-risk-new"),
            "cancel_url": reverse("nonconformance:risk-list"),
            "crumbs": _crumbs(title),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
@_drawn_in_reading
def risk_review(request, pk):
    user = request.user
    risk = get_object_or_404(risks.staff_risks(user), pk=pk)
    if not risks.can_review(user, risk):
        raise PermissionDenied(risks.REVIEW_REFUSAL)
    title = "Record review"
    url = _detail_url(risk)
    form = ReviewForm(
        request.POST if request.method == "POST" else None,
        actor=user,
        risk=risk,
        initial={"expected_revision": risk.revision},
    )
    return _form_response(
        request,
        risk,
        form,
        title=title,
        submit_label=title,
        apply=lambda data: risks.review_risk(actor=user, risk=risk, **data),
        success="Review recorded.",
        unavailable="" if risk.review_on else risks.RETIRED,
        template=FORM,
        extra={"risk": risk, "cancel_url": url, "crumbs": _crumbs(title, risk)},
        keep=f"service-risk-{pk}-review",
        url=url,
        stale=risks.STALE,
    )
