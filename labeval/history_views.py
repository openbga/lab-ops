"""Changes, exports, retirement and the laboratory's periodic review schedule."""

from tempfile import TemporaryFile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Value
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_safe

from core import modules, signoffs
from core.concurrency import one_reading, reading_account
from core.lists import list_response

from . import history, packages
from .common import RETIRED, STALE, may_manage, may_work, read_system, require_worker
from .history_forms import (
    ChangeForm,
    IntervalForm,
    LinkForm,
    RetireForm,
    ReviewFilter,
    ReviewForm,
    UnlinkForm,
    ValidateForm,
    WaiveForm,
)
from .models import RiskLevel
from .register_forms import version_initial

TITLE = "Changes and reviews"
METHODS = ["GET", "HEAD", "POST"]


def _crumbs(system):
    return [
        ("Lab eVal", reverse("labeval:system-list")),
        (system.name, reverse("labeval:system-detail", args=[system.pk])),
        (TITLE, reverse("labeval:history", args=[system.pk])),
    ]


def review_query(user, today):
    return {
        "queryset": history.review_schedule(user, today=today).alias(
            owner_name=Coalesce(
                NullIf(
                    Trim(Concat("owner__first_name", Value(" "), "owner__last_name")), Value("")
                ),
                "owner__username",
            )
        ),
        "form_class": ReviewFilter,
        "search_fields": ("name",),
        "filter_fields": {},
        "refine": lambda qs, data: history.filter_reviews(
            qs, user, today, due=data["due"], mine=data["mine"]
        ),
    }


@login_required
@require_safe
def review_list(request):
    with one_reading():
        user = reading_account(request)
        today = history.lab_day()
        return list_response(
            request,
            **review_query(user, today),
            columns={
                "name": "name",
                "owner": "owner_name",
                "due": "due_on",
                "last": "last_review",
                "interval": "review_months",
            },
            default_sort="due",
            template="labeval/review_list.html",
            title="Review schedule",
            inline=("due", "mine"),
            placeholder="System name",
            extra={"today": today},
        )


@login_required
@require_safe
def history_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        system = read_system(user, pk)
        approved = system.approved
        can_work = may_work(user, system) and not system.is_retired
        reviews = system.reviews.select_related("sign_off")
        for review in reviews:
            try:
                review.facts = history.signed_review(review)
            except ValidationError:
                review.facts = None
        return render(
            request,
            "labeval/history.html",
            {
                "page_title": TITLE,
                "system": system,
                "crumbs": [*_crumbs(system)[:-1], (TITLE, None)],
                "toc": [
                    ("schedule", "Periodic review"),
                    ("notices", "Change notices"),
                    ("linked", "Linked records"),
                    ("reviews", "Signed reviews"),
                    ("packages", "Evidence packages"),
                ],
                "can_manage": may_manage(user) and not system.is_retired,
                "can_work": can_work,
                "approved": approved,
                "can_start": approved and not system.candidate,
                "nc": modules.is_enabled("nonconformance"),
                "due_on": history.review_due_on(system),
                "notices": system.notices.select_related(
                    "created_by", "decision__created_by", "decision__version"
                ),
                "links": system.links.select_related("created_by", "removal__created_by"),
                "reviews": reviews,
                "versions": system.versions.filter(approved_on__isnull=False),
            },
        )


def _errors(form, exc):
    if hasattr(exc, "error_dict"):
        for field, errors in exc.error_dict.items():
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _records(user, form_class, pk, change_pk=None, link_pk=None):
    system = read_system(user, pk)
    if form_class in (RetireForm, IntervalForm) and not may_manage(user):
        raise PermissionDenied
    if form_class in (LinkForm, UnlinkForm) and not modules.is_enabled("nonconformance"):
        raise Http404
    require_worker(user, system)
    notice = get_object_or_404(system.notices, pk=change_pk) if change_pk is not None else None
    link = get_object_or_404(system.links, pk=link_pk) if link_pk is not None else None
    blocked = ""
    if system.is_retired:
        blocked = RETIRED
    elif notice and hasattr(notice, "decision"):
        blocked = "This change already has a decision."
    elif link and hasattr(link, "removal"):
        blocked = "This link was already removed."
    elif form_class is ValidateForm:
        if not system.approved:
            blocked = history.NO_RELEASE
        elif system.candidate:
            blocked = "Finish the version under validation before starting another."
        elif not RiskLevel.objects.filter(is_active=True).exists():
            blocked = "A supervisor needs to add an active risk level before validation."
    return system, notice, link, blocked


def _form(request, keys, form_class, service, title, submit, success):
    form = None
    if request.method == "POST":
        system, _, _, blocked = _records(request.user, form_class, **keys)
        form = form_class(request.POST)
        if form.is_valid() and not blocked:
            try:
                result = service(actor=request.user, **keys, **form.cleaned_data)
            except ValidationError as exc:
                _errors(form, exc)
            else:
                messages.success(request, success)
                if form_class is ValidateForm:
                    return redirect("labeval:plan-detail", system.pk, result.version_id, result.pk)
                if form_class is RetireForm:
                    return redirect("labeval:system-detail", system.pk)
                return redirect("labeval:history", system.pk)
    with one_reading():
        system, notice, link, blocked = _records(reading_account(request), form_class, **keys)
        initial = {"revision": system.revision, "review_months": system.review_months}
        if form_class is ValidateForm:
            initial.update(version_initial(system.approved))
        if form:
            form.data = form.data.copy()
            form.data["revision"] = system.revision
        crumbs = _crumbs(system)
        return render(
            request,
            "labeval/history_form.html",
            {
                "page_title": title,
                "submit_label": submit,
                "system": system,
                "notice": notice,
                "link": link,
                "blocked": blocked,
                "retiring": form_class is RetireForm,
                "validating": form_class is ValidateForm,
                "destructive": form_class in (RetireForm, UnlinkForm),
                "form": form or form_class(initial=initial),
                "cancel_url": crumbs[-1][1],
                "crumbs": [*crumbs, (title, None)],
            },
        )


@login_required
@require_http_methods(METHODS)
def change_add(request, **keys):
    return _form(
        request,
        keys,
        ChangeForm,
        history.add_change,
        "Record change",
        "Record change",
        "Change notice recorded.",
    )


@login_required
@require_http_methods(METHODS)
def change_waive(request, **keys):
    return _form(
        request,
        keys,
        WaiveForm,
        history.waive_change,
        "No validation needed",
        "Record decision",
        "Decision recorded.",
    )


@login_required
@require_http_methods(METHODS)
def change_validate(request, **keys):
    return _form(
        request,
        keys,
        ValidateForm,
        history.validate_change,
        "Start validation",
        "Start validation",
        "Review the copied requirements before approving this plan.",
    )


@login_required
@require_http_methods(METHODS)
def record_link(request, **keys):
    return _form(
        request,
        keys,
        LinkForm,
        history.link_record,
        "Link nonconformance",
        "Link nonconformance",
        "Nonconformance linked.",
    )


@login_required
@require_http_methods(METHODS)
def record_unlink(request, **keys):
    return _form(
        request,
        keys,
        UnlinkForm,
        history.unlink_record,
        "Remove link",
        "Remove link",
        "Link removed.",
    )


@login_required
@require_http_methods(METHODS)
def review_interval(request, **keys):
    return _form(
        request,
        keys,
        IntervalForm,
        history.set_interval,
        "Set review interval",
        "Save interval",
        "Review interval saved.",
    )


@login_required
@require_http_methods(METHODS)
def system_retire(request, **keys):
    return _form(
        request,
        keys,
        RetireForm,
        history.retire_system,
        "Retire system",
        "Retire system",
        "System retired. Its records remain available.",
    )


def _review(user, pk):
    system = read_system(user, pk)
    require_worker(user, system)
    if system.is_retired:
        return system, None, RETIRED
    if not system.approved:
        return system, None, "Review the system after its first approval for use."
    try:
        return system, history.review_facts(system), ""
    except ValidationError as exc:
        return system, None, exc.messages[0]


@login_required
@require_http_methods(METHODS)
def review_sign(request, pk):
    form = None
    if request.method == "POST":
        system, facts, blocked = _review(request.user, pk)
        form = ReviewForm(request.POST, request=request)
        if form.is_valid() and not blocked:
            data = form.cleaned_data
            if data["expected_revision"] != system.revision:
                form.add_error(None, STALE)
            elif data["shown_digest"] != history.signing_key(request.user, facts):
                form.add_error(None, history.CHANGED)
            elif form.check_password():
                try:
                    review = history.sign_review(
                        actor=request.user,
                        pk=pk,
                        revision=data["expected_revision"],
                        conclusion=data["conclusion"],
                        shown=data["shown_digest"],
                        password_hash=form.checked_hash,
                        request_ref=getattr(request, "request_id", ""),
                    )
                except ValidationError as exc:
                    _errors(form, exc)
                else:
                    messages.success(request, "Review signed.")
                    return redirect("labeval:review-detail", pk, review.pk)
    with one_reading():
        user = reading_account(request)
        system, facts, blocked = _review(user, pk)
        initial = {
            "expected_revision": system.revision,
            "shown_digest": history.signing_key(user, facts),
        }
        if form:
            form.data = form.data.copy()
            for key, value in initial.items():
                form.data[key] = value
        title = "Sign review"
        crumbs = _crumbs(system)
        return render(
            request,
            "labeval/review_sign.html",
            {
                "page_title": title,
                "system": system,
                "facts": facts,
                "blocked": blocked,
                "form": form or ReviewForm(request=request, initial=initial),
                "signer": user,
                "roles": signoffs.roles_label(user),
                "cancel_url": crumbs[-1][1],
                "crumbs": [*crumbs, (title, None)],
            },
        )


@login_required
@require_safe
def review_detail(request, pk, review_pk):
    with one_reading():
        system = read_system(reading_account(request), pk)
        review = get_object_or_404(system.reviews.select_related("sign_off"), pk=review_pk)
        try:
            facts = history.signed_review(review)
        except ValidationError:
            facts = None
        title = "Signed review"
        return render(
            request,
            "labeval/review_detail.html",
            {
                "page_title": title,
                "facts": facts,
                "system": system,
                "review": review,
                "signature": review.sign_off,
                "crumbs": [*_crumbs(system), (title, None)],
            },
        )


@login_required
@require_GET
def package(request, pk, version_pk, *, archive=False):
    output = TemporaryFile()
    try:
        packages.export_package(
            output, actor=request.user, pk=pk, version_pk=version_pk, archive=archive
        )
        extension = "zip" if archive else "html"
        response = FileResponse(
            output,
            as_attachment=True,
            filename=f"validation-{pk}-{version_pk}.{extension}",
            content_type="application/zip" if archive else "text/html; charset=utf-8",
        )
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response["Cross-Origin-Resource-Policy"] = "same-origin"
        return response
    except ValidationError as exc:
        output.close()
        messages.error(request, " ".join(exc.messages))
        return redirect("labeval:history", pk)
    except BaseException:
        output.close()
        raise
