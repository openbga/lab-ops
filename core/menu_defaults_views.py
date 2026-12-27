"""Administrator settings for staff menu defaults."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from accounts.roles import ROLES, require_role

from . import menu_defaults
from .concurrency import one_reading, reading_account
from .menu_defaults_forms import MenuDefaultsForm
from .models import Lab


@login_required
@never_cache
def menu_defaults_edit(request):
    form = None
    if request.method == "POST":
        require_role(request.user, "admin")
        form = MenuDefaultsForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                _saved, changed = menu_defaults.save_settings(
                    actor=request.user,
                    choices={role: data[role] for role in ROLES},
                    expected_revision=data["expected_revision"],
                    reason=data["reason"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request, _("Menu defaults saved.") if changed else _("No changes to save.")
                )
                return redirect("dashboard")

    with one_reading():
        require_role(reading_account(request), "admin")
        lab = Lab.objects.only("menu_defaults", "menu_revision").filter(pk=1).first()
    revision = lab.menu_revision if lab else 0
    choices = {
        role: menu_defaults.for_roles([role], lab.menu_defaults if lab else {}) for role in ROLES
    }
    current = []
    if form is None:
        form = MenuDefaultsForm(initial={**choices, "expected_revision": revision})
    else:
        # Keep the submitted options and reason. The next save compares against the values shown.
        form.data = form.data.copy()
        form.data["expected_revision"] = str(revision)
        if form.errors.pop("expected_revision", None) and not form.errors:
            form.add_error(None, _("Review the current defaults and save again."))
        for role, keys in choices.items():
            labels = dict(form.fields[role].choices)
            current.append((form[role].label, ", ".join(str(labels[key]) for key in keys)))
    if lab is None:
        for field in form.fields.values():
            field.disabled = True
    return render(
        request,
        "core/menu_defaults_form.html",
        {
            "page_title": _("Menu defaults"),
            "form": form,
            "current": current,
            "not_ready": menu_defaults.NOT_READY if lab is None else "",
            "cancel_url": reverse("dashboard"),
        },
    )
