"""Administrator setup. The one-time bearer value is rendered only in the successful POST."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, CharField, IntegerField, Q, Value, When
from django.db.models.functions import Cast
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from clients.models import Client, ClientSite
from core.concurrency import one_reading, reading_account
from core.models import AuditEvent
from links.models import ExternalSystem
from request_forms.models import TemplateField
from taxonomy.models import RequestCategory

from . import admin_lookups, services
from .admin_forms import IssueTokenForm, PolicyForm, ReasonForm
from .admin_lookups import require_admin_setup
from .models import Connection, Scope

INDEX = "Inbound API"
SYSTEMS = "External systems"
SYSTEM_BLOCKED = (
    "Activate this system and set its kind to OpenBGA product or Other in External systems."
)
ACCOUNT_BLOCKED = "This system's account can no longer act for this connection."
ISSUE_LIMIT = "Revoke one of the two live tokens or wait for it to expire."
HTTPS_REQUIRED = "Open this page over HTTPS to issue a token."
GRANT_FIELDS = {
    "clients": (Client, (), admin_lookups.client_label),
    "sites": (ClientSite, ("client",), admin_lookups.site_label),
    "categories": (RequestCategory, ("parent",), admin_lookups.category_label),
    "order_categories": (RequestCategory, ("parent",), admin_lookups.category_label),
    "order_fields": (TemplateField, ("template",), admin_lookups.field_label),
}


def _connection(system_id):
    return get_object_or_404(
        Connection.objects.select_related("system", "account"), system_id=system_id
    )


def _detail_url(system):
    return reverse("inbound_admin:detail", args=[system.pk])


def _crumbs(system, title=None, *, connected=True):
    trail = [
        (SYSTEMS, reverse("links:system-list")),
        (INDEX, reverse("inbound_admin:index")),
    ]
    if title is None:
        return [*trail, (system.name, None)]
    if connected:
        trail.append((system.name, _detail_url(system)))
    return [*trail, (title, None)]


def _errors(form, error):
    if hasattr(error, "message_dict"):
        for name, errors in error.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _form(request, form, *, title, system, connected=True, form_status=200, **context):
    return render(
        request,
        "inbound/admin/form.html",
        {
            "page_title": title,
            "crumbs": _crumbs(system, title, connected=connected),
            "cancel_url": _detail_url(system) if connected else reverse("inbound_admin:index"),
            "form": form,
            "system": system,
            **context,
        },
        status=form_status,
    )


def _connection_block(connection):
    if not services.eligible(connection.system):
        return SYSTEM_BLOCKED
    if not services.machine_account(connection.account):
        return ACCOUNT_BLOCKED
    return ""


def _issue_block(request, connection, *, connection_block=None, live_count=None):
    if not request.is_secure():
        return HTTPS_REQUIRED
    if connection_block is None:
        connection_block = _connection_block(connection)
    if connection_block:
        return connection_block
    if live_count is None:
        live_count = connection.tokens.filter(
            revoked_at__isnull=True, expires_at__gt=timezone.now()
        ).count()
    if live_count >= 2:
        return ISSUE_LIMIT
    return ""


def _history(connection):
    token_ids = (
        connection.tokens.annotate(id_text=Cast("pk", output_field=CharField()))
        .order_by()
        .values("id_text")
    )
    events = list(
        AuditEvent.objects.filter(
            Q(
                object_type="inbound.connection",
                object_id=str(connection.pk),
                action__in=("inbound.connected", "inbound.policy"),
            )
            | Q(
                object_type="inbound.token",
                object_id__in=token_ids,
                action__in=("inbound.issued", "inbound.revoked"),
            )
        ).select_related("actor")
    )
    edits = [event for event in events if event.action == "inbound.policy"]
    grant_labels = {}
    for name, (model, relations, label) in GRANT_FIELDS.items():
        ids = {
            pk
            for event in edits
            for state in (event.before, event.after)
            for pk in state.get(name, ())
        }
        grant_labels[name] = {
            obj.pk: label(obj)
            for obj in model.objects.filter(pk__in=ids).select_related(*relations)
        }
    for event in edits:
        event.changes = [
            (
                field.label,
                _policy_history_value(name, event.before[name], grant_labels),
                _policy_history_value(name, event.after[name], grant_labels),
            )
            for name, field in PolicyForm.base_fields.items()
            if name in event.before
            and name in event.after
            and event.before[name] != event.after[name]
        ]
    return events


def _policy_history_value(name, value, grants):
    if name in grants:
        return ", ".join(grants[name].get(pk, f"Record {pk}") for pk in value) or "None"
    if name == "snapshot_keys":
        return ", ".join(value) or "None"
    if name == "snapshot_days":
        return f"{value} days"
    return "Yes" if value else "No"


@transaction.non_atomic_requests
@login_required
@require_safe
def index(request):
    with one_reading():
        require_admin_setup(reading_account(request))
        connected = ExternalSystem.objects.filter(inbound_connection__isnull=False)
        available = ExternalSystem.objects.filter(
            inbound_connection__isnull=True, is_active=True, kind__in=services.SYSTEM_KINDS
        )
        return render(
            request,
            "inbound/admin/index.html",
            {"page_title": INDEX, "connected": connected, "available": available},
        )


@transaction.non_atomic_requests
@login_required
@require_safe
def detail(request, system_id):
    with one_reading():
        require_admin_setup(reading_account(request))
        connection = _connection(system_id)
        now = timezone.now()
        tokens = list(
            connection.tokens.defer("digest")
            .annotate(
                closed=Case(
                    When(revoked_at__isnull=True, expires_at__gt=now, then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                )
            )
            .order_by("closed", "-issued_at", "pk")
        )
        for token in tokens:
            token.scope_labels = [Scope(scope).label for scope in token.scopes]
        history = _history(connection)
        policy_rows = [
            (
                PolicyForm.base_fields[name].label,
                ", ".join(
                    label(obj) for obj in getattr(connection, name).select_related(*relations)
                ),
            )
            for name, (_, relations, label) in GRANT_FIELDS.items()
        ]
        live_count = sum(not token.closed for token in tokens)
        connection_block = _connection_block(connection)
        return render(
            request,
            "inbound/admin/detail.html",
            {
                "page_title": connection.system.name,
                "system": connection.system,
                "connection": connection,
                "crumbs": _crumbs(connection.system),
                "tokens": tokens,
                "live_count": live_count,
                "history": history,
                "policy_rows": policy_rows,
                "connection_block": connection_block,
                "issue_block": _issue_block(
                    request, connection, connection_block=connection_block, live_count=live_count
                ),
            },
        )


@login_required
@require_http_methods(["GET", "POST"])
def connect(request, system_id):
    require_admin_setup(request.user)
    system = get_object_or_404(ExternalSystem, pk=system_id)
    destination = _detail_url(system)
    if Connection.objects.filter(system=system).exists():
        return redirect(destination)
    form = forms.Form(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.connect(actor=request.user, system_id=system.pk)
        except ValidationError as error:
            _errors(form, error)
        else:
            messages.success(request, "System connected.")
            return redirect(destination)
    return _form(
        request,
        form,
        title="Connect system",
        system=system,
        connected=False,
        submit_label="Connect system",
        intro="Connecting this system creates an API identity with no tokens and no ticket grants.",
        blocked="" if services.eligible(system) else SYSTEM_BLOCKED,
        no_required_note=True,
    )


@login_required
@require_http_methods(["GET", "POST"])
def policy(request, system_id):
    require_admin_setup(request.user)
    connection = _connection(system_id)
    form = PolicyForm(
        request.POST if request.method == "POST" else None,
        connection=connection,
    )
    if request.method == "POST" and form.is_valid():
        try:
            services.set_policy(
                actor=request.user, connection_id=connection.pk, **form.cleaned_data
            )
        except ValidationError as error:
            _errors(form, error)
        else:
            messages.success(request, "Access policy saved.")
            return redirect(_detail_url(connection.system))
    return _form(
        request,
        form,
        title="Edit access policy",
        system=connection.system,
        submit_label="Save changes",
        grouped=True,
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
@transaction.atomic
@sensitive_variables("secret")
def issue(request, system_id):
    require_admin_setup(request.user)
    connection = _connection(system_id)
    blocked = _issue_block(request, connection)
    form = IssueTokenForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and not blocked and form.is_valid():
        try:
            token, secret = services.issue_token(
                actor=request.user, connection_id=connection.pk, **form.cleaned_data
            )
        except ValidationError as error:
            _errors(form, error)
        else:
            response = render(
                request,
                "inbound/admin/issued.html",
                {
                    "page_title": "Token issued",
                    "crumbs": _crumbs(connection.system, "Token issued"),
                    "system": connection.system,
                    "detail_url": _detail_url(connection.system),
                    "token_id": token.pk,
                    "expires_at": token.expires_at,
                    "secret": secret,
                },
            )
            response["Referrer-Policy"] = "no-referrer"
            return response
    return _form(
        request,
        form,
        title="Issue token",
        system=connection.system,
        submit_label="Issue token",
        intro="After you issue the token, copy it into the connected system's credential store.",
        blocked=blocked,
        form_status=403 if request.method == "POST" and not request.is_secure() else 200,
    )


@login_required
@require_http_methods(["GET", "POST"])
def revoke(request, system_id, token_id):
    require_admin_setup(request.user)
    connection = _connection(system_id)
    token = get_object_or_404(connection.tokens.defer("digest"), pk=token_id)
    form = ReasonForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and token.is_live and form.is_valid():
        try:
            services.revoke_token(actor=request.user, token_id=token.pk, **form.cleaned_data)
        except ValidationError as error:
            _errors(form, error)
        else:
            messages.success(request, "Token revoked.")
            return redirect(_detail_url(connection.system))
    return _form(
        request,
        form,
        title="Revoke token",
        system=connection.system,
        submit_label="Revoke token",
        intro="Revoking this token stops requests that use it immediately.",
        blocked="" if token.is_live else "This token has expired or was already revoked.",
        token_id=token.pk,
        destructive=True,
    )
