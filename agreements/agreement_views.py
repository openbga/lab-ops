"""Client agreement register and shared agreement records, forms and downloads."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.views.decorators.http import require_http_methods, require_safe

from attachments import scanning
from core.concurrency import one_reading, reading_account
from core.history import read_history
from core.ids import whole_number
from core.lists import list_response
from core.modules import module_view
from documents.services import laboratory_today
from due.common import register_number
from nonconformance.views import _errors

from . import agreement_forms as forms
from . import evidence, history, selectors, services


def _crumbs(client, supplier, agreement):
    if client:
        crumbs = [
            ("Client organizations", reverse("clients:client-list")),
            (client.name, reverse("clients:client-detail", args=[client.pk])),
            ("Agreements", reverse("agreements:client-list", args=[client.pk])),
        ]
    else:
        crumbs = [
            ("Suppliers", reverse("agreements:list")),
            (supplier.name, reverse("agreements:supplier", args=[supplier.pk])),
        ]
    if agreement:
        crumbs.append((agreement.number, reverse("agreements:detail", args=[agreement.pk])))
    return crumbs


@transaction.non_atomic_requests
@login_required
@require_safe
def client_list(request, pk):
    with one_reading():
        actor = reading_account(request)
        client = selectors.client_for(actor, pk)
        manage = selectors.can_manage_client(actor, client)
        rows = selectors.agreements(actor).filter(client=client)
        if not manage and not rows.exists():
            raise Http404
        return list_response(
            request,
            queryset=rows.select_related("reviewer").annotate(
                reference=register_number("AGR-", "pk"),
                state=Case(When(ended_at=None, then=Value("open")), default=Value("ended")),
                due=Case(When(ended_at=None, then="review_due_on")),
            ),
            columns={
                "number": "pk",
                "title": "title",
                "status": "state",
                "start": "starts_on",
                "end": "ends_on",
                "reviewer": "reviewer__username",
                "due": "due",
            },
            default_sort="-number",
            form_class=forms.AgreementFilter,
            search_fields=("reference", "title"),
            filter_fields={"status": "state"},
            inline=("status",),
            placeholder="Agreement number or title",
            template="agreements/contract_list.html",
            title="Agreements",
            extra={"client": client, "can_manage": manage, "today": laboratory_today()},
        )


def _agreement(actor, pk):
    return get_object_or_404(
        selectors.agreements(actor).select_related(
            "client", "supplier", "reviewer", "created_by", "ended_by"
        ),
        pk=pk,
    )


def _manage(actor, record):
    if record.client_id:
        return selectors.can_manage_client(actor, record.client)
    return selectors.can_manage_suppliers(actor)


@transaction.non_atomic_requests
@login_required
@require_safe
def detail(request, pk):
    with one_reading():
        actor = reading_account(request)
        record = _agreement(actor, pk)
        manage = _manage(actor, record)
        unavailable = (
            manage
            and record.client_id
            and not record.ended_at
            and not selectors.people(actor, record.client).filter(pk=record.reviewer_id).exists()
        )
        toc = [
            ("agreement-details-heading", "Agreement details"),
            ("files-heading", "Files"),
        ]
        if record.client_id:
            toc.append(("reviews-heading", "Reviews"))
        toc.append(("history-heading", "History"))
        files = list(
            scanning.with_scan_state(record.files.select_related("uploaded_by").order_by("-pk"))
        )
        reviews = []
        if record.client_id:
            by_id = {file.pk: file for file in files}
            reviews = list(record.reviews.select_related("reviewed_by").order_by("-pk"))
            for review in reviews:
                review.reviewed_file = by_id.get(review.file_id)
        return render(
            request,
            "agreements/contract_detail.html",
            {
                "page_title": record.number,
                "crumbs": _crumbs(record.client, record.supplier, record),
                "nav_item": "suppliers" if record.supplier_id else "clients",
                "toc": toc,
                "agreement": record,
                "can_manage": manage,
                "can_review": record.reviewer_id == actor.pk,
                "reviewer_unavailable": unavailable,
                "today": laboratory_today(),
                "files": files,
                "reviews": reviews,
                "events": read_history(actor, history.FAMILY, pk).entries,
            },
        )


@login_required
@require_safe
def download(request, pk, file_id):
    return evidence.download(actor=request.user, agreement_id=pk, file_id=file_id)


def _entry(request, actor, pk, action):
    """Resolve the party from the address or existing agreement, never from posted fields."""
    client = supplier = record = None
    blocked = ""
    if action == "client":
        client = selectors.client_for(actor, pk)
        if not selectors.can_manage_client(actor, client):
            raise PermissionDenied
        if not client.is_active:
            blocked = "You can only add an agreement to an active client organization."
    elif action == "supplier":
        supplier = get_object_or_404(selectors.suppliers(actor), pk=pk)
        if supplier.retired_at:
            blocked = "You cannot add an agreement to a retired supplier."
    else:
        record = _agreement(actor, pk)
        client, supplier = record.client, record.supplier
        if action == "review":
            if not client:
                raise Http404
            if record.reviewer_id != actor.pk:
                raise PermissionDenied("Only the named reviewer can record a review.")
        elif not _manage(actor, record):
            raise PermissionDenied
        if record.ended_at:
            blocked = "This agreement has ended."

    target = record or client or supplier
    data = request.POST if request.method == "POST" else None
    if (
        data is not None
        and not blocked
        and whole_number(data.get("expected_revision")) != target.revision
    ):
        blocked = "This record changed after you opened it. Reload it before saving."
    initial = {"expected_revision": target.revision}
    if action == "review":
        form = forms.ReviewForm(data, initial=initial)
        title = "Record review"
    elif action == "end":
        form = forms.EndForm(data, initial=initial)
        title = "End agreement"
    else:
        if record:
            initial.update(
                title=record.title,
                starts_on=record.starts_on,
                ends_on=record.ends_on,
                reviewer=record.reviewer_id,
                review_due_on=record.review_due_on,
            )
        form = forms.AgreementForm(
            data,
            request.FILES or None,
            initial=initial,
            actor=actor,
            client=client,
            agreement=record,
        )
        title = "Edit agreement" if record else "Add agreement"
    crumbs = _crumbs(client, supplier, record)
    return {
        "page_title": title,
        "nav_item": "suppliers" if supplier else "clients",
        "keep": f"agreement-{action}" if action in {"review", "end"} else "",
        "crumbs": [*crumbs, (title, None)],
        "cancel_url": crumbs[-1][1],
        "submit_label": "Save changes" if action == "change" else title,
        "destructive": action == "end",
        "client": client,
        "supplier": supplier,
        "agreement": record,
        "current_file": record.files.first() if record else None,
        "form": form,
        "blocked": blocked,
    }


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def entry(request, pk, action):
    template = "agreements/contract_form.html"
    with one_reading():
        actor = reading_account(request)
        context = _entry(request, actor, pk, action)
        form = context["form"]
        if not form.is_bound or context["blocked"] or not form.is_valid():
            return render(request, template, context)
    target = (
        {"agreement": context["agreement"]} if context["agreement"] else {action: context[action]}
    )
    save, success = {
        "client": (services.create, "Agreement added."),
        "supplier": (services.create, "Agreement added."),
        "change": (services.edit, "Agreement saved."),
        "review": (services.review, "Review recorded."),
        "end": (services.end, "Agreement ended."),
    }[action]
    try:
        saved = save(actor=actor, **target, **form.cleaned_data)
    except ValidationError as exc:
        # Eligibility and assignment can change while a save waits for a lock.
        with one_reading():
            context = _entry(request, reading_account(request), pk, action)
            if not context["blocked"]:
                _errors(context["form"], exc)
            return render(request, template, context)
    messages.success(request, success)
    return redirect("agreements:detail", pk=saved.pk)


page = module_view(selectors.MODULE)
client_path = "clients/<int:pk>/"
supplier_path = "suppliers/<int:pk>/agreements/new/"
record_path = "<int:pk>/"
agreement_urls = [
    path(client_path, page(client_list), name="client-list"),
    path(client_path + "new/", page(entry), {"action": "client"}, name="client-create"),
    path(supplier_path, page(entry), {"action": "supplier"}, name="supplier-create"),
    path(record_path, page(detail), name="detail"),
    path(record_path + "edit/", page(entry), {"action": "change"}, name="change"),
    path(record_path + "review/", page(entry), {"action": "review"}, name="review"),
    path(record_path + "end/", page(entry), {"action": "end"}, name="end"),
    path(record_path + "files/<int:file_id>/", page(download), name="download"),
]
