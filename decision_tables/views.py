"""Admin setup pages for published decision tables. Validation stays in the domain services."""

import secrets
from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_role
from attachments.downloads import file_response
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.grids import GridRequest, active_filters, shown
from core.lists import list_response
from core.lookups import role_holders, staff_label
from request_forms.models import FieldKind
from routing.fields import load_catalog
from taxonomy.choices import Priority
from teams.models import Team

from . import services
from .forms import ConfirmForm, UploadForm
from .importing import is_formula_like
from .models import DecisionTable, DecisionTableVersion

TITLE = "Decision tables"
REFERENCE_TITLE = "CSV column reference"
TABLE_COLUMNS = {
    "name": "name",
    "purpose": "purpose",
    "version": "current_version__number",
    "rows": "current_version__row_count",
    "published": "current_version__created_at",
}
OUTPUT_LABELS = {
    "team": "Set team",
    "set_priority": "Set priority",
    "approvers": "Named approvers",
    "approver_team": "Approver team",
}
REFERENCE_COLUMNS = {"code": 0, "label": 1}
PREVIEW_MINUTES = 15


@dataclass(frozen=True)
class PendingImport:
    token: str
    table_id: int | None
    name: str
    content: bytes
    preview: services.Preview


def _table(pk):
    return get_object_or_404(
        DecisionTable.objects.select_related("current_version", "template"), pk=pk
    )


@login_required
@require_safe
def table_list(request):
    require_role(request.user, "admin")
    return list_response(
        request,
        queryset=DecisionTable.objects.select_related("current_version", "template"),
        columns=TABLE_COLUMNS,
        default_sort="name",
        form_class=SearchFilter,
        search_fields=("name",),
        filter_fields={},
        template="decision_tables/table_list.html",
        title=TITLE,
        placeholder="Table name",
    )


@transaction.non_atomic_requests
@login_required
@require_safe
def table_detail(request, pk):
    with one_reading():
        require_role(reading_account(request), "admin")
        table = _table(pk)
        hidden = set(
            services.restricted_versions(request.user, table.versions.all()).values_list(
                "pk", flat=True
            )
        )
        return render(
            request,
            "decision_tables/table_detail.html",
            {
                "page_title": table.name,
                "table": table,
                "version": table.current_version,
                "hidden_versions": hidden,
                "history": table.versions.select_related("actor").order_by("number"),
            },
        )


@login_required
@require_safe
def version_export(request, pk, number):
    require_role(request.user, "admin")
    version = get_object_or_404(DecisionTableVersion, table_id=pk, number=number)
    try:
        data = services.export_version(actor=request.user, version_id=version.pk)
    except PermissionDenied as exc:
        raise Http404 from exc
    return file_response(
        data,
        content_type="text/csv; charset=utf-8",
        size=len(data),
        filename=f"decision-table-{pk}-version-{number}.csv",
    )


def _stage_key(request):
    # Shared across server processes. A session has room for one validated file and cannot
    # pick up another signed-in session's preview even if it knows the posted token.
    return f"decision-table-preview:{request.user.pk}:{request.session.session_key}"


def _stage(request, table_id, name, content, preview):
    pending = PendingImport(secrets.token_urlsafe(24), table_id, name, content, preview)
    cache.set(_stage_key(request), pending, timeout=PREVIEW_MINUTES * 60)
    return pending


def _pending(request, table_id, token):
    pending = cache.get(_stage_key(request))
    if pending and pending.table_id == table_id and constant_time_compare(pending.token, token):
        return pending
    return None


def _show_upload(request, table, form, *, pending=None, confirm=None, errors=()):
    preview = pending.preview if pending else None
    differences = _differences(preview) if preview else ()
    return render(
        request,
        "decision_tables/upload.html",
        {
            "page_title": "Import new version" if table else "New decision table",
            "table": table,
            "list_url": reverse("decision_tables:table-list"),
            "cancel_url": (
                reverse("decision_tables:table-detail", args=[table.pk])
                if table
                else reverse("decision_tables:table-list")
            ),
            "form": form,
            "preview": preview,
            "name": pending.name if pending else "",
            "confirm": confirm,
            "errors": errors,
            "differences": differences,
            "more_differences": (
                preview.added + preview.changed + preview.removed > len(differences)
                if preview
                else False
            ),
            "preview_minutes": PREVIEW_MINUTES,
        },
    )


def _differences(preview):
    team_ids = {
        pk
        for change in preview.differences
        for pk in (change.old_team, change.new_team)
        if pk is not None
    }
    teams = dict(Team.objects.filter(pk__in=team_ids).values_list("pk", "name"))
    priorities = dict(Priority.choices)

    ids = {
        int(code)
        for change in preview.differences
        for names in (change.old_people, change.new_people)
        for code in names.split()
    }
    staff = (
        {str(user.pk): staff_label(user) for user in role_holders().filter(pk__in=ids)}
        if ids
        else {}
    )

    def result(team, priority, people):
        labels = [f"{staff.get(code, 'Unavailable staff')} (ID {code})" for code in people.split()]
        return " · ".join(filter(None, (teams.get(team), priorities.get(priority), *labels)))

    return [
        {
            "change": change,
            "previous": result(change.old_team, change.old_priority, change.old_people),
            "proposed": result(change.new_team, change.new_priority, change.new_people),
        }
        for change in preview.differences
    ]


def _confirm_upload(request, table):
    confirm = ConfirmForm(request.POST)
    valid = confirm.is_valid()
    table_id = table.pk if table else None
    token = confirm.cleaned_data.get("token", "")
    pending = _pending(request, table_id, token)
    reason = confirm.cleaned_data.get("reason", "")
    initial = {"reason": reason, "name": confirm.cleaned_data.get("name", "")}
    if not pending:
        return _show_upload(
            request,
            table,
            UploadForm(table=table, initial=initial),
            errors=("This preview is no longer available. Choose the file and check it again.",),
        )
    if not valid:
        return _show_upload(request, table, None, pending=pending, confirm=confirm)
    initial.update(name=pending.name, template=pending.preview.template_id)
    try:
        version = services.import_table(
            actor=request.user,
            name=pending.name,
            content=pending.content,
            reason=reason,
            expected_version=pending.preview.expected_version,
            digest=pending.preview.digest,
            table_id=table_id,
            purpose=pending.preview.purpose,
            template=pending.preview.template_id,
        )
    except ValidationError as exc:
        return _show_upload(
            request,
            table,
            UploadForm(table=table, initial=initial),
            errors=exc.messages,
        )
    messages.success(request, f"Imported version {version.number} of {version.table.name}.")
    # The version check prevents reusing this preview, including in concurrent requests.
    return redirect("decision_tables:table-detail", pk=version.table_id)


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def upload(request, pk=None):
    require_role(request.user, "admin")
    table = _table(pk) if pk is not None else None
    if table:
        try:
            services.require_version_access(request.user, table.current_version)
        except PermissionDenied as exc:
            raise Http404 from exc
    if request.method != "POST":
        return _show_upload(request, table, UploadForm(table=table))
    if request.POST.get("step") == "confirm":
        return _confirm_upload(request, table)

    form = UploadForm(request.POST, request.FILES, table=table)
    if form.is_valid():
        name = table.name if table else form.cleaned_data["name"]
        content = form.cleaned_data["file"]
        template = table.template if table else form.cleaned_data["template"]
        purpose = DecisionTable.Purpose.APPROVERS if template else DecisionTable.Purpose.ROUTING
        try:
            preview = services.preview_import(
                actor=request.user,
                name=name,
                content=content,
                table_id=pk,
                purpose=purpose,
                template=template,
            )
        except ValidationError as exc:
            field = (
                "name" if "name" in form.fields and getattr(exc, "code", "") == "name" else "file"
            )
            form.add_error(field, exc)
        else:
            pending = _stage(request, pk, name, content, preview)
            confirm = ConfirmForm(
                initial={
                    "token": pending.token,
                    "reason": form.cleaned_data["reason"],
                    "name": name,
                }
            )
            return _show_upload(request, table, None, pending=pending, confirm=confirm)
    return _show_upload(request, table, form)


def _reference_response(request, template, rows, *, default_sort, **context):
    try:
        grid = GridRequest.parse(request.GET, REFERENCE_COLUMNS, default_sort=default_sort)
    except ValueError:
        return HttpResponseBadRequest("Choose a valid sort order and page size.")
    form = SearchFilter({"q": grid.query})
    valid = form.is_valid()
    if valid:
        search = form.cleaned_data["q"].casefold()
        rows = [row for row in rows if search in row[0].casefold() or search in row[1].casefold()]
        index = REFERENCE_COLUMNS[grid.sort.removeprefix("-")]
        rows.sort(key=lambda row: row[index].casefold(), reverse=grid.sort.startswith("-"))
        shown(request, grid)
    else:
        rows = []
    return render(
        request,
        template,
        {
            **context,
            "filter_form": form,
            "page_obj": Paginator(rows, grid.per_page).get_page(grid.page_number),
            "q": grid.query,
            "sort": grid.sort,
            "active_filters": active_filters(request, form),
        },
    )


@login_required
@require_safe
def table_reference(request):
    require_role(request.user, "admin")
    rows = [(key, field.label) for key, field in load_catalog(actor=request.user).items()]
    return _reference_response(
        request,
        "decision_tables/table_reference.html",
        rows,
        page_title=REFERENCE_TITLE,
        default_sort="label",
        max_columns=services.MAX_COLUMNS,
    )


@login_required
@require_safe
def column_reference(request, column):
    require_role(request.user, "admin")
    if column == "approvers":
        choices = [(str(user.pk), staff_label(user)) for user in role_holders()]
        label = OUTPUT_LABELS[column]
        guidance = (
            "Use one or more staff IDs separated by spaces. Each approval row needs named "
            "staff, an approver team or both."
        )
    elif column in {"team", "approver_team"}:
        teams = Team.objects.filter(is_active=True)
        if column == "approver_team":
            teams = teams.filter(memberships__user__in=role_holders()).distinct()
        choices = [(str(pk), name) for pk, name in teams.values_list("pk", "name")]
        label = OUTPUT_LABELS[column]
        guidance = (
            "Use one staffed team's code to request a decision from any eligible member."
            if column == "approver_team"
            else "Use an active team's code to set the team. Leave the cell blank to keep the team."
        )
    elif column == "set_priority":
        choices = Priority.choices
        label = OUTPUT_LABELS[column]
        guidance = (
            "Use a priority code to set the priority. Leave the cell blank to keep the priority."
        )
    else:
        field = load_catalog(actor=request.user).get(column)
        if not field:
            raise Http404("This CSV column is not available.")
        choices = [(code, label) for code, label in field.choices if not is_formula_like(code)]
        label = field.label
        if field.kind == FieldKind.NUMBER:
            return render(
                request,
                "decision_tables/column_reference.html",
                {"column": column, "page_title": label, "numeric": True},
            )
        guidance = (
            "Use one code for an item or choice the answer must include. "
            if field.multiple
            else "Use one code for the value to match. "
        ) + "Leave the cell blank to match any value, including a missing answer."
    return _reference_response(
        request,
        "decision_tables/column_reference.html",
        choices,
        page_title=label,
        column=column,
        guidance=guidance,
        default_sort="label",
    )
