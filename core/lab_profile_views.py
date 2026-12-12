"""Laboratory profile pages: the profile every staff role reads, and the admin role's forms.

Who may change what, and every rule on a change, live in core.lab_profile; these views only
collect input, show the service's errors on the form and redirect to the profile.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.handlers.exception import response_for_exception
from django.db import transaction
from django.db.models import Exists
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.roles import require_role, require_staff, roles_and_capabilities
from attachments import scanning
from clients.permissions import MANAGE_ROLES as CLIENT_ROLES
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

from . import lab_profile as service
from . import modules
from .concurrency import (
    one_reading,
    protect_form,
    reading_account,
    record_token,
)
from .grids import active_filters
from .lab_profile_forms import (
    CertificateFilter,
    LabCertificateForm,
    LabCertificateRemoveForm,
    LabContactForm,
    LabIdentityForm,
    LabLogoForm,
    ModuleSwitchForm,
)
from .lists import list_rows, toolbar_context
from .models import Lab, LabCertificate, LabCertificateFile, LabContact

CERTIFICATE_ACTIONS = (
    "lab.certificate_added",
    "lab.certificate_changed",
    "lab.certificate_removed",
)
CONTACT_ACTION = "lab.contact_changed"
HISTORY_LIMIT = 20
# A contact form opened from another page returns there: the fixed marker in ?from= names a
# route, so no address is ever taken from the request.
CONTACT_RETURNS = {"security": "security-settings"}


def _lab():
    return Lab.objects.filter(pk=1).first()


def _service_errors(form, exc):
    """Show a service ValidationError on the form, under the field it names where it names one."""
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            for error in errors:
                form.add_error(name if name in form.fields else None, error)
    else:
        for message in exc.messages:
            form.add_error(None, message)


def _saved(request, laboratory_id, changed, message):
    if changed:
        messages.success(request, message)
    else:
        messages.info(request, "No changes to save.")
    return redirect("lab-profile", laboratory_id)


def _history(laboratory_id):
    events = service.history(HISTORY_LIMIT, laboratory_id=laboratory_id)
    previous = {}
    for event in events:
        if event.action in CERTIFICATE_ACTIONS:
            values = event.after or event.before or {}
            event.detail = " ".join(
                str(values[key]) for key in ("authority", "number") if values.get(key)
            )
            previous_evidence = (event.before or {}).get("evidence")
            if previous_evidence and previous_evidence != (event.after or {}).get("evidence"):
                previous[event] = previous_evidence
        elif event.action == CONTACT_ACTION:
            event.detail = contact_label(event)
    if previous:
        files = scanning.with_scan_state(
            LabCertificateFile.objects.filter(laboratory_id=laboratory_id)
        ).in_bulk(previous.values())
        for event, pk in previous.items():
            if pk in files:
                event.previous_evidence = files[pk]
                event.history_extra = "core/_certificate_history_evidence.html"
    return events


def contact_label(event):
    """Which contact a lab.contact_changed event changed and who it names, from the event alone:
    "Privacy contact: Compliance Office", "...: Compliance Office, now Example Privacy Desk",
    "...: Compliance Office, cleared"."""
    before, after = event.before or {}, event.after or {}
    label = dict(LabContact.Kind.choices).get(after.get("kind") or before.get("kind", ""), "")
    old, new = before.get("name", ""), after.get("name", "")
    if old and not new:
        names = f"{old}, cleared"
    elif old and new and old != new:
        names = f"{old}, now {new}"
    else:
        names = new
    return ": ".join(part for part in (label, names) if part)


def certificate_list_query(user, today, *, laboratory_id=None):
    require_staff(user)
    queryset = LabCertificate.objects.filter(Exists(Lab.objects.filter(pk=1))).select_related(
        "owner"
    )
    if laboratory_id is not None:
        queryset = queryset.filter(laboratory_id=laboratory_id)
    return {
        "queryset": queryset,
        "form_class": CertificateFilter,
        "filter_fields": {"kind": "kind"},
        "refine": lambda queryset, cleaned: queryset.filter(
            service.certificate_end_condition(today, cleaned["certificates"])
        ),
    }


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
def lab_profile(request, laboratory_id):
    # One reading for the access check and the whole page: the panels and the history agree.
    # The page is drawn after the reading, so what drawing writes is not done inside it.
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        laboratory = get_object_or_404(PerformingLaboratory, pk=laboratory_id)
        lab = _lab()
        can_manage = lab is not None and service.can_manage(reader)
        today = timezone.localdate(timezone=timezone.get_default_timezone())
        form = CertificateFilter(request.GET)
        chips = active_filters(request, form) if form.is_valid() else []
        certificates = (
            service.certificates_with_state(
                today,
                list_rows(
                    request.GET,
                    **certificate_list_query(reader, today, laboratory_id=laboratory_id),
                ),
                laboratory_id=laboratory_id,
            )
            if lab
            else []
        )
        scanning.preload(row.evidence for row in certificates if row.evidence_id)
        for row in certificates:
            row.state_label, row.state_tone = service.CERTIFICATE_STATES[row.state]
        context = {
            "page_title": laboratory.name,
            "laboratory": laboratory,
            "initial_laboratory": laboratory_id == INITIAL_LABORATORY_ID,
            "regions": list(laboratory.regions.all())
            if can_manage and not laboratory.all_regions
            else [],
            "active_teams": list(laboratory.teams.filter(is_active=True)) if can_manage else [],
            "toc": [
                ("profile-heading", "Location"),
                ("details-heading", "Contact details"),
                ("logo-heading", "Logo"),
                ("contacts-heading", "Security and privacy contacts"),
                ("director-heading", "Laboratory director"),
                ("certificates-heading", "Certificates"),
                ("history-heading", "History"),
            ]
            if lab
            else [],
            "lab": lab,
            "logo": service.display_logo(laboratory),
            "certificates": certificates,
            "total": len(certificates),
            "filter_form": form,
            "active_filters": chips,
            **toolbar_context(form, chips, inline=CertificateFilter.base_fields),
            "can_manage": can_manage,
            "lab_token": record_token(laboratory) if can_manage else "",
            "contacts": service.contacts(laboratory_id=laboratory_id) if lab else [],
            "directors": [service.director(laboratory_id=laboratory_id)] if lab else [],
            "history": _history(laboratory_id) if lab else [],
            **roles,
        }
    return render(request, "core/lab_profile.html", context)


def menu_reading(request, reader):
    """The menu's reading of the module switches and of the reader's roles and capabilities, taken
    in the page's one reading so the menu agrees with the page (they override the context
    processor's)."""
    modules.states_for(request)
    roles, capabilities = roles_and_capabilities(reader)
    return {
        "user_roles": roles,
        "user_capabilities": capabilities,
        "can_manage_clients": bool(roles & set(CLIENT_ROLES)),
    }


def _module_title(enable, name):
    return f"Turn {'on' if enable else 'off'} {name[:1].lower()}{name[1:]}"


@login_required
def lab_module(request, key):
    """Turn one optional module on or off (the admin role), with a reason. The form carries the
    state it asks for and the switch's revision it showed, both from one reading of the switch."""
    require_role(request.user, *modules.MODULE_ROLES)
    state = next((row for row in modules.states() if row["key"] == key), None)
    if state is None:
        raise Http404("No such module.")
    form = ModuleSwitchForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": state["revision"],
            "enabled": "0" if state["is_enabled"] else "1",
        },
    )
    enable = not state["is_enabled"]
    if request.method == "POST":
        if form.is_valid():
            enable = form.cleaned_data["enabled"]
            try:
                modules.set_enabled(
                    actor=request.user,
                    key=key,
                    enabled=enable,
                    expected_revision=form.cleaned_data["expected_revision"],
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                messages.success(request, "Module turned on." if enable else "Module turned off.")
                return redirect("locations:overview")
        else:
            # The title follows what the posted form asks for, never a second reading.
            enable = form["enabled"].value() == "1"
    title = _module_title(enable, state["name"])
    response = render(
        request,
        "core/lab_module_form.html",
        {
            "page_title": title,
            "form": form,
            "module": state,
            "enable": enable,
            "submit_label": "Turn on" if enable else "Turn off",
        },
    )
    add_never_cache_headers(response)  # a refused form shows the reason typed again
    return response


def _never_stored(view):
    """Every answer of the view, its refusals included (a 403, a 404, the sign-in redirect), is
    marked never to be stored by the browser or a proxy: a refused form shows what was typed."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except (Http404, PermissionDenied) as exc:
            response = response_for_exception(request, exc)
        add_never_cache_headers(response)
        return response

    return wrapped


@_never_stored
@login_required
def lab_contact_edit(request, laboratory_id, kind):
    """Record, change or clear the security contact, the privacy contact or the laboratory director
    (the admin role), with a reason. The title, the initial values and the revision the form
    carries all come from one reading of the contact; a change saved in between is refused with
    the input kept."""
    require_role(request.user, *service.PROFILE_ROLES)
    if kind not in LabContact.Kind.values:
        raise Http404("No such contact.")
    laboratory = get_object_or_404(PerformingLaboratory, pk=laboratory_id)
    origin = request.GET.get("from", "")
    back = CONTACT_RETURNS.get(origin) if laboratory_id == INITIAL_LABORATORY_ID else None
    cancel_url = reverse(back) if back else reverse("lab-profile", args=[laboratory_id])
    contact = service.contact(kind, laboratory_id=laboratory_id)
    label = contact.get_kind_display()
    form = None
    if _lab() is not None:
        form = LabContactForm(
            request.POST if request.method == "POST" else None,
            initial={
                **service.contact_values(contact),
                "expected_revision": contact.revision,
                "original_state": record_token(contact),
            },
        )
        if request.method == "POST" and form.is_valid():
            try:
                _, changed = service.save_contact(
                    actor=request.user,
                    laboratory_id=laboratory_id,
                    kind=kind,
                    expected_state=form.cleaned_data["original_state"],
                    values={name: form.cleaned_data[name] for name in service.CONTACT_FIELDS},
                    expected_revision=form.cleaned_data["expected_revision"],
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                if changed:
                    messages.success(request, f"{label} saved.")
                else:
                    messages.info(request, "No changes to save.")
                return redirect(cancel_url)
    response = render(
        request,
        "core/lab_contact_form.html",
        {
            "page_title": f"Edit {label.lower()}",
            "form": form,
            "contact_label": label,
            "laboratory": laboratory,
            "from_security": bool(back),
            "cancel_url": cancel_url,
        },
    )
    return response


def _form_page(
    request,
    laboratory,
    form,
    *,
    title,
    submit_label,
    multipart=False,
    notes=(),
    evidence=None,
    destructive=False,
):
    return render(
        request,
        "core/lab_profile_form.html",
        {
            "page_title": title,
            "laboratory": laboratory,
            "form": form,
            "submit_label": submit_label,
            "multipart": multipart,
            "notes": notes,
            "evidence": evidence,
            "destructive": destructive,
        },
    )


@login_required
def lab_profile_edit(request, laboratory_id):
    require_role(request.user, *service.PROFILE_ROLES)
    laboratory = get_object_or_404(PerformingLaboratory, pk=laboratory_id)
    form = None
    if _lab() is not None:
        form = LabIdentityForm(
            request.POST if request.method == "POST" else None, instance=laboratory
        )
        protect_form(form, laboratory)
        if request.method == "POST" and form.is_valid():
            try:
                _, changed = service.save_identity(
                    actor=request.user,
                    laboratory_id=laboratory_id,
                    values={name: form.cleaned_data[name] for name in LabIdentityForm.Meta.fields},
                    expected_state=form.cleaned_data["original_state"],
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(request, laboratory_id, changed, "Contact details saved.")
    return _form_page(
        request,
        laboratory,
        form,
        title="Edit contact details",
        submit_label="Save changes",
        notes=("Clients see the phone and email on their portal home.",)
        if laboratory_id == INITIAL_LABORATORY_ID
        else (),
    )


@login_required
def lab_logo_edit(request, laboratory_id):
    require_role(request.user, *service.PROFILE_ROLES)
    laboratory = get_object_or_404(PerformingLaboratory, pk=laboratory_id)
    form = None
    if _lab() is not None:
        posted = request.method == "POST"
        form = LabLogoForm(request.POST if posted else None, request.FILES if posted else None)
        protect_form(form, laboratory)
        if posted and form.is_valid():
            try:
                _, changed = service.set_logo(
                    actor=request.user,
                    laboratory_id=laboratory_id,
                    uploaded=form.cleaned_data["logo"],
                    expected_state=form.cleaned_data["original_state"],
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(request, laboratory_id, changed, "Logo saved.")
    replacing = laboratory.logo_id is not None
    return _form_page(
        request,
        laboratory,
        form,
        title="Replace logo" if replacing else "Upload logo",
        submit_label="Replace logo" if replacing else "Upload logo",
        multipart=True,
        notes=(
            "The portal shows the logo when available. Earlier logos stay on file."
            if laboratory_id == INITIAL_LABORATORY_ID
            else "Earlier logos stay on file.",
        ),
    )


@login_required
@require_POST
def lab_logo_remove(request, laboratory_id):
    require_role(request.user, *service.PROFILE_ROLES)
    try:
        # The page's confirmation always sends the token; a request without one is refused.
        _, changed = service.remove_logo(
            actor=request.user,
            laboratory_id=laboratory_id,
            expected_state=request.POST.get("original_state", ""),
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("lab-profile", laboratory_id)
    return _saved(request, laboratory_id, changed, "Logo removed.")


@login_required
@require_GET
def lab_logo_image(request, sha256):
    """Staff may open any stored logo (the profile history shows earlier ones); a client portal
    account only the laboratory's current logo, which its portal home shows."""
    if request.user.client_id is not None:
        current = service.logo_facts(
            PerformingLaboratory.objects.filter(pk=INITIAL_LABORATORY_ID).first()
        )
        if not request.user.is_active or not current or current["sha256"] != sha256:
            raise Http404("No such logo.")
    else:
        require_staff(request.user)
    found = service.logo_image(sha256)
    if found is None:
        raise Http404("No such logo.")
    data, content_type = found
    response = HttpResponse(data, content_type=content_type)
    response["X-Content-Type-Options"] = "nosniff"
    # Scan status and the portal's current logo may change independently of the hash.
    add_never_cache_headers(response)
    return response


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_certificate_edit(request, laboratory_id, pk=None):
    require_role(request.user, *service.PROFILE_ROLES)
    laboratory = get_object_or_404(PerformingLaboratory, pk=laboratory_id)
    instance = (
        get_object_or_404(LabCertificate, pk=pk, laboratory=laboratory) if pk is not None else None
    )
    title = f"Edit {instance}" if instance else "Add certificate"
    form = None
    if _lab() is not None:
        form = LabCertificateForm(
            request.POST if request.method == "POST" else None,
            request.FILES if request.method == "POST" else None,
            instance=instance,
        )
        protect_form(form, instance or laboratory)
        if request.method == "POST" and form.is_valid():
            try:
                _, changed = service.save_certificate(
                    actor=request.user,
                    laboratory_id=laboratory_id,
                    instance=form.save(commit=False),
                    expected_state=form.cleaned_data["original_state"],
                    files=form.cleaned_data["files"],
                    reason=form.cleaned_data.get("reason", ""),
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(
                    request,
                    laboratory_id,
                    changed,
                    "Certificate saved." if instance else "Certificate added.",
                )
    return _form_page(
        request,
        laboratory,
        form,
        title=title,
        submit_label="Save changes" if instance else "Add certificate",
        multipart=True,
        notes=("Enter the details as issued by the authority.",),
        evidence=instance.evidence if instance else None,
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_certificate_remove(request, laboratory_id, pk):
    require_role(request.user, *service.PROFILE_ROLES)
    laboratory = get_object_or_404(PerformingLaboratory, pk=laboratory_id)
    instance = get_object_or_404(LabCertificate, laboratory=laboratory, pk=pk)
    form = LabCertificateRemoveForm(request.POST if request.method == "POST" else None)
    protect_form(form, instance)
    if request.method == "POST" and form.is_valid():
        try:
            removed = service.remove_certificate(
                actor=request.user,
                laboratory_id=laboratory_id,
                pk=pk,
                expected_state=form.cleaned_data["original_state"],
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            _service_errors(form, exc)
        else:
            messages.success(
                request,
                f"Removed certificate {removed['authority']} {removed['number']}.",
            )
            return redirect("lab-profile", laboratory_id)
    return _form_page(
        request,
        laboratory,
        form,
        title=f"Remove certificate {instance}",
        submit_label="Remove certificate",
        notes=("The details and any evidence stay in the laboratory profile history.",),
        destructive=True,
    )


@login_required
@require_GET
def lab_certificate_file(request, laboratory_id, file_id):
    return service.download_certificate(
        actor=request.user, laboratory_id=laboratory_id, file_id=file_id
    )
