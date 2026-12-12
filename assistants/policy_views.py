"""The Assistant access overview and the two administrator dialogs."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import ROLE_LABELS, require_role
from core import demo
from core.concurrency import one_reading, reading_account
from core.models import AuditEvent

from . import base, policy
from .models import Client, DeskAction, Disclosure, Group
from .policy_forms import ClientForm, PolicyForm


@transaction.non_atomic_requests
@login_required
@require_safe
def settings_page(request):
    from .registry import catalog

    with one_reading():
        require_role(reading_account(request), "admin")
        settings = base.current_policy()
        registered = list(Client.objects.select_related("agreed_by"))
        history = list(
            AuditEvent.objects.filter(action__in=(policy.POLICY_ACTION, policy.CLIENT_ACTION))
            .select_related("actor")
            .order_by("-occurred_at")[:20]
        )
        for event in history:
            if event.action == policy.POLICY_ACTION:
                event.title = "Assistant access changed"
            elif event.before:
                event.title = "Assistant registration changed"
            else:
                event.title = "Assistant registered"
            event.detail = event.after.get("name", "")
        context = {
            "page_title": "Assistant access",
            "settings": settings,
            "changed_by": settings.changed_by if settings.changed_by_id else None,
            "resource": base.resource(),
            "demo": AuditEvent.objects.filter(
                action=demo.SEAL_ACTION, object_type="core.lab", object_id="1"
            ).exists(),
            "role_names": [ROLE_LABELS[role] for role in settings.roles],
            "group_names": [Group(group).label for group in settings.groups],
            "classes": [Disclosure(key).label for key in settings.classes],
            "action_names": [DeskAction(key).label for key in settings.actions],
            "registered": registered,
            "assistant_allowed": settings.metadata_hosts
            or any(client.is_active for client in registered),
            "catalog": catalog(settings),
            "history": history,
            "toc": [
                ("access-heading", "Connection settings"),
                ("assistants-heading", "Registered assistants"),
                ("lookups-heading", "Look-ups and actions"),
                ("history-heading", "History"),
            ],
        }
    return render(request, "assistants/policy.html", context)


def _form(request, *, title, form_type, obj, fields, save, **kwargs):
    form = form_type(
        request.POST if request.method == "POST" else None,
        initial={**policy.values(obj, fields), "expected_revision": obj.revision},
    )
    if form.is_bound and form.is_valid():
        try:
            changed = save(
                actor=request.user,
                expected_revision=form.cleaned_data["expected_revision"],
                new={key: form.cleaned_data[key] for key in fields},
                reason=form.cleaned_data["reason"],
                **kwargs,
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            if changed:
                messages.success(request, "Assistant access saved.")
            else:
                messages.info(request, "No changes to save.")
            return redirect("assistants:settings")
    return render(
        request,
        "assistants/policy_form.html",
        {
            "page_title": title,
            "form": form,
            "cancel_url": reverse("assistants:settings"),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def edit(request):
    require_role(reading_account(request), "admin")
    return _form(
        request,
        title="Edit assistant access",
        form_type=PolicyForm,
        obj=base.current_policy(),
        fields=policy.POLICY_FIELDS,
        save=policy.save_policy,
    )


@login_required
@require_http_methods(["GET", "POST"])
def client_edit(request, pk=None):
    require_role(reading_account(request), "admin")
    client = get_object_or_404(Client, pk=pk) if pk is not None else Client(revision=0)
    return _form(
        request,
        title="Edit assistant" if pk is not None else "Add assistant",
        form_type=ClientForm,
        obj=client,
        fields=policy.CLIENT_FIELDS,
        save=policy.save_client,
        pk=pk,
    )
