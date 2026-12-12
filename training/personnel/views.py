"""Private sections on a training history and actions on one person's records."""

from collections.abc import Callable
from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from attachments import scanning
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lookups import staff_label
from core.modules import is_enabled, module_view
from documents.services import laboratory_today
from training.competence import selectors as competence
from training.forms import _version_label
from training.policies import MODULE, may_manage

from . import evidence, forms, history, selectors, services

NAMESPACE = "training:personnel"
INELIGIBLE = "This staff member is no longer eligible for new records or corrections."
STALE = (
    "This record changed after you opened it. Open the current record to compare "
    "before trying again."
)


def _position(actor, record):
    if record and record.position_version_id:
        return selectors.readable_position(actor, record.position_version_id)
    return None


def _eligible(person):
    return selectors.active_staff().filter(pk=person.pk).exists()


def person_context(request, actor, person):
    """Called inside the training page's reading, after its own authorization."""
    if not selectors.can_view(actor, person):
        return {"hide_training_title": True}
    manage = selectors.can_manage(actor, person)
    record = selectors.personnel_file(person)
    supervisor = record.supervisor if record else None
    documents = is_enabled("documents")
    position = _position(actor, record) if documents else None
    today = laboratory_today()
    credentials = selectors.visible_credentials(actor, person.pk)
    return {
        "toc": [
            ("personnel-heading", "Personnel"),
            ("credentials-heading", "Credentials"),
            ("training-heading", "Training and acknowledgements"),
            ("assessments-heading", "Recent competency assessments"),
            ("authorizations-heading", "Recent task authorizations"),
        ],
        "personnel": {
            "manage": manage,
            "admin": selectors.can_admin(actor),
            "eligible": manage and _eligible(person),
            "history_id": record.pk
            if history.show_history(actor, record, documents=documents)
            else None,
            "supervisor": staff_label(supervisor) if supervisor else "",
            "supervisor_unavailable": supervisor
            and not selectors.supervisors().filter(pk=supervisor.pk).exists(),
            "documents": documents,
            "position": position,
            "position_label": _version_label(position) if position else "",
            "retired": position and position.status(today) != "effective",
            "credentials": Paginator(credentials, 10).get_page(request.GET.get("credentials")),
            "today": today,
            "ineligible": INELIGIBLE,
            "assessments": competence.assessments(actor).filter(record__person=person)[:3],
            "authorizations": competence.authorizations(actor).filter(record__person=person)[:3],
        },
    }


def _credential(actor, person, pk):
    return get_object_or_404(selectors.visible_credentials(actor, person.pk), pk=pk)


def _crumbs(actor, person):
    crumbs = [("Training", reverse("training:list"))]
    if may_manage(actor):
        crumbs.append(("People", reverse("training:people")))
    crumbs.append((staff_label(person), reverse("training:person", args=[person.pk])))
    return crumbs


@module_view(MODULE)
@login_required
@require_safe
def detail(request, person_id, pk):
    with one_reading():
        actor = reading_account(request)
        person = selectors.require_person(actor, person_id)
        credential = _credential(actor, person, pk)
        files = list(credential.files.select_related("uploaded_by").order_by("-pk"))
        scanning.preload([*files, credential.evidence] if credential.evidence_id else files)
        manage = selectors.can_manage(actor, person)
        return render(
            request,
            "training/personnel/detail.html",
            {
                "page_title": credential.name,
                "crumbs": [*_crumbs(actor, person), (credential.number, None)],
                "person": person,
                "credential": credential,
                "files": files,
                "manage": manage,
                "eligible": manage and _eligible(person),
                "ineligible": INELIGIBLE,
                "today": laboratory_today(),
            },
        )


@module_view(MODULE)
@login_required
@require_safe
def file(request, person_id, pk, file_id):
    return evidence.download(
        actor=request.user, person_id=person_id, credential_id=pk, file_id=file_id
    )


@dataclass(frozen=True)
class Action:
    title: str
    submit: str
    success: str
    save: Callable


ACTIONS = {
    "supervisor": Action(
        "Edit supervisor", "Save supervisor", "Supervisor saved.", services.set_supervisor
    ),
    "position": Action(
        "Edit position description",
        "Save position description",
        "Position description saved.",
        services.set_position,
    ),
    "create": Action(
        "Add credential", "Add credential", "Credential added.", services.add_credential
    ),
    "edit": Action(
        "Correct credential", "Save correction", "Correction saved.", services.update_credential
    ),
    "withdraw": Action(
        "Withdraw credential",
        "Withdraw credential",
        "Credential withdrawn.",
        services.withdraw_credential,
    ),
}


def _entry(request, actor, person, name, credential):
    data = request.POST if request.method == "POST" else None
    files = request.FILES if request.method == "POST" else None
    eligible = _eligible(person)
    blocked = current = ""
    initial = {}
    if name in {"supervisor", "position"}:
        record = selectors.personnel_file(person)
        initial["expected_revision"] = record.revision if record else 0
        if name == "supervisor":
            supervisor = record.supervisor if record else None
            if supervisor:
                current = staff_label(supervisor)
                if eligible:
                    initial["supervisor"] = supervisor.pk
            form = forms.SupervisorForm(data, initial=initial, person=person, eligible=eligible)
        else:
            position = _position(actor, record)
            if position:
                current = _version_label(position)
                if eligible:
                    initial["version"] = position.pk
            form = forms.PositionForm(
                data, initial=initial, actor=actor, person=person, eligible=eligible
            )
        # A former member's picker is disabled. Do not treat a previously opened
        # assignment form as a request to clear it after their account changes.
        field = "supervisor" if name == "supervisor" else "version"
        if not eligible and (not current or (data and data.get(field))):
            blocked = INELIGIBLE
    elif name == "create":
        form = forms.CredentialForm(data, files)
        if not eligible:
            blocked = INELIGIBLE
    else:
        initial["expected_revision"] = credential.revision
        if name == "withdraw":
            form = forms.WithdrawForm(data, initial=initial)
        else:
            for field in forms.CredentialForm.base_fields:
                if field != "files":
                    initial[field] = getattr(credential, field)
            form = forms.CorrectionForm(data, files, initial=initial, credential=credential)
            if not eligible:
                blocked = INELIGIBLE
        if credential.withdrawn_at:
            blocked = "This credential has already been withdrawn."
    if data is not None and "expected_revision" in initial:
        revision = whole_number(data.get("expected_revision"))
        if revision != initial["expected_revision"]:
            blocked = STALE
    return form, blocked, current


def _form_response(request, person, name, credential, form, blocked, current):
    action = ACTIONS[name]
    crumbs = _crumbs(request.user, person)
    if credential:
        url = reverse(f"{NAMESPACE}:detail", args=[person.pk, credential.pk])
        crumbs.append((credential.number, url))
    return render(
        request,
        "training/personnel/form.html",
        {
            "page_title": action.title,
            "crumbs": [*crumbs, (action.title, None)],
            "cancel_url": crumbs[-1][1],
            "person_label": staff_label(person),
            "credential": credential,
            "current": current,
            "form": form,
            "grouped": isinstance(form, forms.CredentialForm),
            "blocked": blocked,
            "submit_label": action.submit,
            "destructive": name == "withdraw",
        },
    )


def _load(request, person_id, name, pk):
    actor = reading_account(request)
    person = selectors.require_person(actor, person_id, manage=True)
    if name == "supervisor" and not selectors.can_admin(actor):
        raise PermissionDenied
    if name == "position" and not is_enabled("documents"):
        raise Http404
    credential = _credential(actor, person, pk) if pk is not None else None
    return person, credential, _entry(request, actor, person, name, credential)


@module_view(MODULE)
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def entry_form(request, person_id, name, pk=None):
    with one_reading():
        person, credential, entry = _load(request, person_id, name, pk)
        form, blocked, _ = entry
        if request.method != "POST" or blocked or not form.is_valid():
            return _form_response(request, person, name, credential, *entry)
        data = form.cleaned_data
        if credential:
            data["credential"] = credential
        else:
            data["person"] = person
    action = ACTIONS[name]
    try:
        saved = action.save(actor=request.user, **data)
    except ValidationError as exc:
        # Reauthorize on the current assignment before re-rendering a failed save.
        with one_reading():
            person, credential, entry = _load(request, person_id, name, pk)
            form, blocked, _ = entry
            if not blocked:
                if hasattr(exc, "error_dict"):
                    for key, errors in exc.error_dict.items():
                        form.add_error(key if key in form.fields else None, ValidationError(errors))
                else:
                    form.add_error(None, exc)
            return _form_response(request, person, name, credential, *entry)
    messages.success(request, action.success)
    if name in {"supervisor", "position"}:
        return redirect("training:person", person_id=person.pk)
    return redirect(f"{NAMESPACE}:detail", person_id=person.pk, pk=saved.pk)
