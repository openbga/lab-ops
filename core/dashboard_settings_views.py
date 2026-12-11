"""The Dashboard settings page: the laboratory's settings for the figures on the dashboards
(core.dashboard_settings), for the admin role, with a reason."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from accounts.roles import require_role

from . import dashboard_settings
from .concurrency import one_reading
from .dashboard_settings_forms import DashboardSettingsForm

TITLE = "Dashboard settings"
REDRAWN = "The settings were read again: compare them with what you entered, then save again."


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _reading():
    """The settings, their newest changes and how many changes there are, in one reading
    (core.concurrency.one_reading): the revision the form carries and the changes it lists are
    of the same moment."""
    with one_reading():
        return (
            dashboard_settings.current(),
            list(dashboard_settings.history()),
            dashboard_settings.history_count(),
        )


@login_required
def dashboard_settings_edit(request):
    """Change the dashboards' settings (the admin role), with a reason. The form carries the
    revision of the settings it shows. A form refused for any reason is drawn again with the
    settings and their history as they stand then, and their revision, so that it can be sent
    again once compared; a change saved in between refuses the first send."""
    require_role(request.user, *dashboard_settings.MANAGER_ROLES)
    if request.method == "POST":
        # Decided by the service, which holds the account and takes the settings' lock; read
        # for the page only if it is drawn again.
        current = history = changes = None
        form = DashboardSettingsForm(request.POST)
    else:
        current, history, changes = _reading()
        form = DashboardSettingsForm(
            initial={
                "waiting_on_client_days": current.waiting_on_client_days,
                "complaint_days": current.complaint_days,
                "expected_revision": current.revision,
            }
        )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            _stored, changed = dashboard_settings.save_settings(
                actor=request.user,
                waiting_on_client_days=data["waiting_on_client_days"],
                complaint_days=data["complaint_days"],
                expected_revision=data["expected_revision"],
                reason=data["reason"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(
                request, "Dashboard settings saved." if changed else "No changes to save."
            )
            return redirect("dashboard")
    if current is None:
        # A refused form: drawn again with the settings as they stand now and their revision,
        # read together, so what it shows and what it sends agree.
        current, history, changes = _reading()
        form.data = form.data.copy()
        form.data["expected_revision"] = str(current.revision)
        if form.errors.pop("expected_revision", None) and not form.errors:
            form.add_error(None, REDRAWN)
    # Drawn in the laboratory's time zone, as the Dashboard is: the times of the changes it lists.
    with timezone.override(timezone.get_default_timezone()):
        response = render(
            request,
            "core/dashboard_settings_form.html",
            {
                "page_title": TITLE,
                "form": form,
                "current": current,
                "history": history,
                "changes": changes,
                "cancel_url": reverse("dashboard"),
            },
        )
    add_never_cache_headers(response)  # a refused page shows what was typed again
    return response
