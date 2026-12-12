"""Software register, each page drawn in one reading with the account read in it."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef, Prefetch, Q, Value
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.lists import list_response
from core.models import AuditEvent, SignOff

from . import register
from .common import (
    RETIRED,
    STALE,
    may_manage,
    may_work,
    read_system,
    require_reader,
    require_worker,
)
from .history import review_due_on
from .models import ReleaseDecision, RiskLevel, SoftwareSystem, SoftwareVersion
from .register_forms import (
    AddVersionForm,
    OwnerForm,
    RetireRiskForm,
    RiskForm,
    SystemFilter,
    SystemForm,
    WithdrawForm,
    version_initial,
)

Status = SoftwareVersion.Status
TITLE = "Lab eVal"
RISK_TITLE = "Risk scale"


def system_query(user):
    """The dashboard counts the same systems as the register, once per system."""
    require_reader(user)

    def refine(systems, data):
        if data["mine"]:
            systems = systems.filter(owner=user)
        status = data["status"]
        if status in ("active", "retired"):
            systems = systems.filter(retired_on__isnull=status == "active")
        versions = SoftwareVersion.objects.filter(system_id=OuterRef("pk"))
        if status == "withdrawn":
            versions = versions.filter(status=Status.RETIRED, approved_on__isnull=True)
        elif status in (Status.APPROVED, Status.VALIDATING):
            versions = versions.filter(status=status)
        if data["risk_level"]:
            versions = versions.filter(risk_level=data["risk_level"])
        if data["q"]:
            versions = versions.filter(
                Q(system__name__icontains=data["q"])
                | Q(supplier__icontains=data["q"])
                | Q(label__icontains=data["q"])
                | Q(intended_use__icontains=data["q"])
            )
        if (
            data["q"]
            or data["risk_level"]
            or status in ("withdrawn", Status.APPROVED, Status.VALIDATING)
        ):
            return systems.filter(Exists(versions))
        return systems

    return {
        "queryset": SoftwareSystem.objects.select_related("owner")
        .alias(
            owner_name=Coalesce(
                NullIf(
                    Trim(Concat("owner__first_name", Value(" "), "owner__last_name")), Value("")
                ),
                "owner__username",
            )
        )
        .prefetch_related(
            Prefetch(
                "versions",
                queryset=SoftwareVersion.objects.select_related("risk_level").only(
                    "system_id", "status", "approved_on", "label", "limits", "risk_level__name"
                ),
            )
        ),
        "form_class": SystemFilter,
        "search_fields": (),
        "filter_fields": {},
        "refine": refine,
    }


@login_required
@require_safe
def system_list(request):
    with one_reading():
        user = reading_account(request)
        query = system_query(user)
        return list_response(
            request,
            **query,
            columns={"name": "name", "owner": "owner_name", "added": "created_at"},
            default_sort="name",
            template="labeval/system_list.html",
            title=TITLE,
            inline=("status", "mine"),
            more=("risk_level",),
            placeholder="System, version, supplier or use",
            extra={
                "can_manage": may_manage(user),
                "has_risk": RiskLevel.objects.filter(is_active=True).exists(),
            },
        )


def _history(system, versions):
    labels = {version.pk: version.label for version in versions}
    entries = AuditEvent.objects.filter(
        object_type=system._meta.label_lower,
        object_id=str(system.pk),
        action__startswith="labeval.",
    ).select_related("actor")
    # Read the frozen signer names in one query, without the full test and evidence records.
    signatures = (
        SignOff.objects.filter(record_type__startswith="labeval.")
        .defer("content")
        .in_bulk([entry.after["sign_off"] for entry in entries if "sign_off" in entry.after])
    )
    for entry in entries:
        signature = signatures.get(entry.after.get("sign_off"))
        if (
            signature
            and signature.checksum == entry.after.get("checksum")
            and signature.signed_by_id == entry.actor_id
        ):
            entry.signature = signature
        entry.title = entry.action.rsplit(".", 1)[-1].replace("_", " ").capitalize()
        version_id = entry.after.get("version_id", entry.after.get("version"))
        if isinstance(version_id, dict):
            version_id = version_id.get("version_id")
        if isinstance(version_id, int) and version_id in labels:
            entry.detail = f"Version {labels[version_id]}"
        if entry.action == "labeval.registered":
            entry.title = "System registered"
            entry.detail = f"Version {entry.after['label']} · Owner {entry.after['owner']}"
        elif entry.action == "labeval.owner_changed":
            entry.changes = [("Owner", entry.before["owner"], entry.after["owner"])]
        elif entry.action == "labeval.review_interval_changed":
            entry.changes = [
                (
                    "Review interval (months)",
                    entry.before["review_months"],
                    entry.after["review_months"],
                )
            ]
        elif entry.action == "labeval.package_exported":
            entry.title = "Evidence package exported"
            entry.detail = (
                f"Version {labels[version_id]} · {entry.after['format'].upper()} "
                f"· Evidence files checked {entry.after['files']}"
            )
        elif entry.action == "labeval.release_signed":
            capacity = ReleaseDecision.Capacity(entry.after["capacity"]).label
            if entry.after["complete"]:
                entry.title = ReleaseDecision.Outcome(entry.after["outcome"]).label
            else:
                entry.title = "First release signature recorded"
            entry.detail = f"Version {labels[version_id]} · {capacity}"
    return entries


def _home():
    return (TITLE, reverse("labeval:system-list"))


@login_required
@require_safe
def system_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        system = read_system(user, pk)
        versions = list(system.versions.select_related("risk_level", "created_by"))
        approved = next((v for v in versions if v.status == Status.APPROVED), None)
        candidate = next((v for v in versions if v.status == Status.VALIDATING), None)
        toc = [("details-heading", "Details")]
        for version in versions:
            version.anchor = f"version-{version.pk}"
            version.retired = version.status == Status.RETIRED
            status = version.get_status_display()
            if version.retired and not version.approved_on:
                status = "Withdrawn"
            elif version.limits and not version.retired:
                status = "Approved with limits"
            version.heading = f"{status} · {version.label}"
            toc.append((version.anchor, version.heading))
        toc.append(("history-heading", "History"))
        return render(
            request,
            "labeval/system_detail.html",
            {
                "page_title": system.name,
                "system": system,
                "approved": approved,
                "candidate": candidate,
                "versions": versions,
                "review_due": review_due_on(system) if system.review_months else None,
                "can_work": may_work(user, system) and not system.is_retired,
                "can_manage": may_manage(user) and not system.is_retired,
                "has_risk": RiskLevel.objects.filter(is_active=True).exists(),
                "crumbs": [_home(), (system.name, None)],
                "history": _history(system, versions),
                "toc": toc,
            },
        )


@login_required
@require_safe
def risk_list(request):
    with one_reading():
        user = reading_account(request)
        require_reader(user)
        return render(
            request,
            "labeval/risk_list.html",
            {
                "page_title": RISK_TITLE,
                "levels": RiskLevel.objects.all(),
                "can_manage": may_manage(user),
                "crumbs": [_home(), (RISK_TITLE, None)],
                "history": AuditEvent.objects.filter(
                    object_type=RiskLevel._meta.label_lower
                ).select_related("actor"),
            },
        )


def _check_form(user, *, pk, version_pk, risk, worker):
    require_reader(user)
    context = {}
    if not worker and not may_manage(user):
        raise PermissionDenied
    if pk is not None:
        if risk:
            context["level"] = get_object_or_404(RiskLevel, pk=pk)
        else:
            system = read_system(user, pk)
            if worker:
                require_worker(user, system)
            context["system"] = system
            if version_pk is not None:
                context["version"] = get_object_or_404(system.versions, pk=version_pk)
    return context


def _form(
    request,
    form_class,
    service,
    title,
    submit,
    success,
    *,
    pk=None,
    version_pk=None,
    risk=False,
    worker=False,
    destructive=False,
):
    args = {"pk": pk, "version_pk": version_pk, "risk": risk, "worker": worker}
    form = None
    if request.method == "POST":
        _check_form(request.user, **args)
        form = form_class(request.POST)
        if form.is_valid():
            kwargs = {
                key: value
                for key, value in (("pk", pk), ("version_pk", version_pk))
                if value is not None
            }
            try:
                result = service(actor=request.user, **kwargs, **form.cleaned_data)
            except ValidationError as exc:
                if hasattr(exc, "error_dict"):
                    for name, errors in exc.error_dict.items():
                        form.add_error(name if name in form.fields else None, errors)
                else:
                    form.add_error(None, exc)
            else:
                messages.success(request, success)
                if risk:
                    return redirect("labeval:risk-list")
                return redirect("labeval:system-detail", pk=pk or result.pk)

    with one_reading():
        context = _check_form(reading_account(request), **args)
        system = context.get("system")
        crumbs = [_home()]
        initial = {}
        if risk:
            crumbs.append((RISK_TITLE, reverse("labeval:risk-list")))
        if system:
            crumbs.append((system.name, reverse("labeval:system-detail", args=[system.pk])))
            initial["revision"] = system.revision
            context["approved"] = system.versions.filter(status=Status.APPROVED).first()
            context["candidate"] = system.versions.filter(status=Status.VALIDATING).first()
            if form_class is AddVersionForm:
                initial.update(version_initial(context["approved"] or system.versions.first()))
            if form:
                if (
                    form.cleaned_data.get("revision") != system.revision
                    and STALE not in form.non_field_errors()
                ):
                    form.add_error(None, STALE)
                # A stale post cannot save. Keep the user's input alongside the current record.
                form.data = form.data.copy()
                form.data["revision"] = str(system.revision)
        unavailable = ""
        if system and system.is_retired:
            unavailable = RETIRED
        elif form_class is AddVersionForm and context["candidate"]:
            unavailable = "A version is already under validation. Finish it before adding another."
        elif version_pk and context["version"].status != Status.VALIDATING:
            unavailable = "Only a version under validation can be withdrawn."
        elif risk and pk and not context["level"].is_active:
            unavailable = "This risk level is already retired."
        elif (
            issubclass(form_class, (SystemForm, AddVersionForm))
            and not RiskLevel.objects.filter(is_active=True).exists()
        ):
            unavailable = (
                "A supervisor must add an active risk level before you can save this form."
            )
        return render(
            request,
            "labeval/register_form.html",
            {
                **context,
                "form": form or form_class(initial=initial),
                "page_title": title,
                "submit_label": submit,
                "destructive": destructive,
                "cancel_url": crumbs[-1][1],
                "crumbs": [*crumbs, (title, None)],
                "unavailable": unavailable,
            },
        )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def system_create(request):
    return _form(
        request,
        SystemForm,
        register.register_system,
        "New system",
        "Register system",
        "System registered.",
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def system_owner(request, pk):
    return _form(
        request,
        OwnerForm,
        register.change_owner,
        "Change owner",
        "Change owner",
        "Owner changed.",
        pk=pk,
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def version_add(request, pk):
    return _form(
        request,
        AddVersionForm,
        register.add_version,
        "Add version",
        "Add version",
        "Version added for validation.",
        pk=pk,
        worker=True,
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def version_withdraw(request, pk, version_pk):
    return _form(
        request,
        WithdrawForm,
        register.withdraw_version,
        "Withdraw version",
        "Withdraw version",
        "Version withdrawn.",
        pk=pk,
        version_pk=version_pk,
        worker=True,
        destructive=True,
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def risk_add(request):
    return _form(
        request,
        RiskForm,
        register.add_risk_level,
        "Add risk level",
        "Add risk level",
        "Risk level added.",
        risk=True,
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def risk_retire(request, pk):
    return _form(
        request,
        RetireRiskForm,
        register.retire_risk_level,
        "Retire risk level",
        "Retire risk level",
        "Risk level retired.",
        pk=pk,
        risk=True,
        destructive=True,
    )
