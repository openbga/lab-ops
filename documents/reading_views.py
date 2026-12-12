"""Reading pages of the controlled documents module (documents.reading): each person's To read
list and acknowledgement form, who has read a version (with its CSV export), and the forms that
assign a document for reading and remove an assignment.

Every page starts from documents.selectors (a laboratory role; 404 while the module is off). A page,
and a form opened with GET, is drawn in one reading of the database with the account read in it
(core.concurrency.one_reading), on one laboratory day (services.one_day). Each person reads only
their own requests; who has read a version is read by those who read every version of the
document (supervisors and approvers of its type).
"""

import csv
import io

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef, Prefetch
from django.forms.utils import ErrorDict
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts import confirmation
from attachments import scanning
from core import signing
from core.concurrency import one_reading, reading_account
from core.grids import active_filters
from core.ids import whole_number
from core.lists import list_response, toolbar_context
from core.modules import ModuleOff
from locations import quality

from . import reading, selectors, services
from .forms import (
    SHOW_ACKNOWLEDGED,
    SHOW_LAPSED,
    AcknowledgeForm,
    AssignForm,
    ReaderFilter,
    RemoveAssignmentForm,
    ToReadFilter,
)
from .models import ReadingAssignment, ReadingRequest, Version
from .views import (
    LIST_TITLE,
    _account_now,
    _carry_digest,
    _carry_revision,
    _cell,
    _crumbs,
    _document_form,
    _document_or_404,
    _document_url,
    _errors,
    _form_reading,
    _moment,
    _render,
    _still_staff,
    _version_status,
)

TO_READ_TITLE = "To read"


# ------------------------------------------------------------------------------ the To read list


TO_READ_COLUMNS = {
    "number": "version__document__number",
    "title": "version__document__title",
    "laboratory": "version__document__laboratory__name",
    "version": "version__label",
    "asked": "asked_on",
    "acknowledged": "acknowledged_at",
    "lapsed": "version__retired_on",
}


def _show(today):
    def refine(queryset, cleaned):
        queryset = quality.filter_laboratory(
            queryset, cleaned.get("laboratory"), field="version__document__laboratory"
        )
        show = cleaned.get("show") or ""
        if show == SHOW_ACKNOWLEDGED:
            return queryset.filter(sign_off__isnull=False)
        if show == SHOW_LAPSED:
            return queryset.filter(sign_off__isnull=True, version__retired_on__lte=today)
        return reading.waiting_requests(queryset, today)

    return refine


def to_read_query(user, today):
    """The To read list's query for `user` on the laboratory day `today`, as its page passes it to
    list_response and a dashboard row to core.lists.list_rows: the person's own reading
    requests."""
    selectors.staff_documents(user)  # 404 while the module is off, 403 for non-staff
    return {
        "queryset": reading.with_standing(ReadingRequest.objects.filter(person=user))
        .select_related("sign_off")
        .prefetch_related(
            Prefetch(
                "version",
                queryset=scanning.with_scan_state(
                    Version.objects.select_related("document__laboratory")
                ),
            )
        ),
        "form_class": ToReadFilter,
        "search_fields": ("version__document__number", "version__document__title"),
        "filter_fields": {},
        "refine": _show(today),
    }


@never_cache
@login_required
def to_read(request):
    """The person's own reading requests: those waiting (the default view), those acknowledged
    and those that lapsed. Drawn in one reading on one laboratory day."""
    with one_reading(), services.one_day():
        user = reading_account(request)
        today = services.laboratory_today()
        return list_response(
            request,
            # Authorized there: 404 while the module is off, 403 for non-staff.
            **to_read_query(user, today),
            columns=TO_READ_COLUMNS,
            default_sort="asked",
            template="documents/to_read.html",
            title=TO_READ_TITLE,
            inline=("show", "laboratory"),
            placeholder="Number or title",
            extra={"today": today},
        )


# ------------------------------------------------------------------------------ acknowledging


def _version_of(document, version_pk):
    version = Version.objects.filter(document=document, pk=version_pk).first()
    if version is None:
        raise Http404(services.NOT_FOUND)
    return version


def _own_request(user, version):
    found = reading.own_request(user, version)
    if found is None:
        raise Http404("You are not asked to read this version.")
    return found


@login_required
@_form_reading(signing_form=True)
def acknowledge(request, pk, version_pk):
    """Acknowledge the version in effect the person is asked to read, signed with the password
    entered again. A version that can no longer be acknowledged (acknowledged already, no longer
    in effect) is refused before the password is checked, and the form is drawn again without its
    submit."""
    user = request.user
    try:
        document = _document_or_404(user, pk)
        version = _version_of(document, version_pk)
        own = _own_request(user, version)
    except PermissionDenied, Http404:
        if request.method == "POST":
            signing.refused(request, AcknowledgeForm.signing_kind)
        raise

    def blocked(own, document, version, user):
        return reading.acknowledge_refusal(
            own, version, services.laboratory_today()
        ) or services.independent_refusal(user, document, version, AcknowledgeForm.signing_kind)

    refusal = blocked(own, document, version, user)
    if refusal and request.method != "POST":
        messages.info(request, refusal)
        return redirect(_document_url(document))
    form = AcknowledgeForm(
        request.POST if request.method == "POST" else None,
        request=request,
        initial={"expected_revision": document.revision},
    )
    form.bind_history("document-reading", own.pk)

    def digest(document, version, signer):
        return services.digest_shown(reading.reading_facts(document, version), signer)

    if request.method == "POST":
        posted = str(request.POST.get("shown_digest", "") or "")
        shown_changed = posted != digest(document, version, _account_now(user))
        stale = whole_number(request.POST.get("expected_revision")) != document.revision
        if refusal or shown_changed or stale:
            form.refused()
            form.is_valid()
            form.add_error(
                None, refusal or (services.SHOWN_CHANGED if shown_changed else services.STALE)
            )
        elif form.check_signing():
            try:
                reading.acknowledge(
                    actor=user,
                    document=document,
                    version_id=version.pk,
                    proof=form.proof,
                    reason=form.cleaned_data["reason"],
                    expected_revision=form.cleaned_data["expected_revision"],
                    shown_digest=form.cleaned_data["shown_digest"],
                    request_ref=getattr(request, "request_id", "") or "",
                )
            except ValidationError as exc:
                _errors(form, exc)
            except ModuleOff:
                raise
            except PermissionDenied as exc:
                if not _still_staff(user):
                    raise
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request, f"Acknowledged: version {version.label} of {document.number}."
                )
                return redirect(reverse("documents:to-read"))

    def draw(document, version, own, signer, unavailable=""):
        _carry_digest(form, digest(document, version, signer), unavailable)
        title = f"Acknowledge version {version.label}"
        today = services.laboratory_today()
        return _render(
            request,
            "documents/reading_acknowledge.html",
            {
                "page_title": title,
                "form": form,
                "document": document,
                "version": _version_status(version, today),
                # The version's file and summary only while every staff role reads it (in
                # effect), or for those who read every version of the document.
                "show_facts": version.status(today) == "effective"
                or selectors.reads_every_version(signer, document),
                "own": own,
                "signer": signer,
                "submit_label": "Sign acknowledgement",
                "cancel_url": reverse("documents:to-read"),
                "crumbs": [
                    (LIST_TITLE, None),
                    (TO_READ_TITLE, reverse("documents:to-read")),
                    (document.number, _document_url(document)),
                    (title, None),
                ],
                "unavailable": unavailable,
            },
        )

    if request.method != "POST":
        return draw(document, version, own, user)
    # Drawn again as the document, the version, the request and the signer now stand, from one
    # reading; a request that can no longer be acknowledged says why and offers no submit.
    with one_reading(), services.one_day():
        user = reading_account(request)
        document = _document_or_404(user, pk)
        version = _version_of(document, version_pk)
        own = _own_request(user, version)
        _carry_revision(form, document.revision)
        unavailable = blocked(own, document, version, user)
        if unavailable and unavailable not in form.non_field_errors():
            form.add_error(None, unavailable)
        if unavailable:
            for field in (
                confirmation.USERNAME_FIELD,
                confirmation.PASSWORD_FIELD,
                confirmation.CODE_FIELD,
                "history_boundary",
            ):
                form.errors.pop(field, None)
        else:
            form.redraw_history("document-reading", own.pk)
        return draw(document, version, own, user, unavailable)


# ------------------------------------------------------------------------------ who has read it


def _readable_version(user, pk, version_pk):
    """The document and one of its versions, for those who read every version of it: 404 for
    other staff, as the version's forms, after selectors.staff_documents has refused (403) an
    account without a laboratory role or a portal account."""
    document = _document_or_404(user, pk)
    version = _version_of(document, version_pk)
    if not selectors.reads_every_version(user, document):
        raise Http404(services.NOT_FOUND)
    return document, version


@never_cache
@login_required
@require_GET
def version_reading(request, pk, version_pk):
    """Who is asked to read one version, who has acknowledged it and who has not, since when."""
    with one_reading(), services.one_day():
        user = reading_account(request)
        document, version = _readable_version(user, pk, version_pk)
        today = services.laboratory_today()
        form = ReaderFilter(request.GET)
        requests = []
        export_url = None
        if form.is_valid():
            laboratory = form.cleaned_data["laboratory"]
            requests = reading.version_requests(version, today, laboratory=laboratory)
            export_url = reverse(
                "documents:version-reading-export",
                args=[pk, version_pk],
                query={"laboratory": laboratory.pk} if laboratory else None,
            )
        chips = active_filters(request, form)
        title = f"Reading of version {version.label}"
        response = _render(
            request,
            "documents/version_reading.html",
            {
                "page_title": title,
                "document": document,
                "version": _version_status(version, today),
                "requests": requests,
                "counts": reading.counts(requests),
                "today": today,
                "crumbs": _crumbs(document, title),
                "export_url": export_url,
                "filter_form": form,
                "active_filters": chips,
                **toolbar_context(form, chips, inline=("laboratory",)),
            },
        )
    return response


EXPORT_HEADER = (
    "Number",
    "Title",
    "Version",
    "Effective from",
    "Retired from",
    "Person",
    "Username",
    "Status",
    "Asked from",
    "Acknowledged at",
    "Signed as",
    "Lapsed on",
    "Meaning",
    "Performing laboratory",
    "Reader laboratory filter",
)


@never_cache
@login_required
@require_GET
def version_reading_export(request, pk, version_pk):
    """Who has read one version, as a CSV file: one row per person asked, with where their
    request stands on the laboratory's day of the moment that names the file."""
    stamp = timezone.localtime(timezone.now(), timezone.get_default_timezone())
    with one_reading(), services.one_day(stamp.date()):
        user = reading_account(request)
        document, version = _readable_version(user, pk, version_pk)
        today = services.laboratory_today()
        form = ReaderFilter(request.GET)
        if not form.is_valid():
            return HttpResponseBadRequest("Choose a reader laboratory from the list.")
        laboratory = form.cleaned_data["laboratory"]
        out = io.StringIO()
        out.write("\ufeff")  # spreadsheets then read the file as UTF-8
        writer = csv.writer(out)
        writer.writerow(EXPORT_HEADER)
        for row in reading.version_requests(version, today, laboratory=laboratory):
            person = row.person
            writer.writerow(
                [
                    _cell(document.number),
                    _cell(document.title),
                    _cell(version.label),
                    version.effective_from.isoformat() if version.effective_from else "",
                    version.retired_on.isoformat() if version.retired_on else "",
                    _cell(person.get_full_name() or person.username),
                    _cell(person.username),
                    row.status_label,
                    row.asked_on.isoformat(),
                    _moment(row.acknowledged_at),
                    _cell(row.sign_off.signer_name) if row.sign_off_id else "",
                    version.retired_on.isoformat() if row.status == reading.LAPSED_STATUS else "",
                    row.sign_off.get_meaning_display() if row.sign_off_id else "",
                    _cell(document.laboratory_label),
                    _cell(laboratory.name) if laboratory else "All readers",
                ]
            )
    response = HttpResponse(out.getvalue(), content_type="text/csv; charset=utf-8")
    number = "".join(c if c.isalnum() or c in "-_." else "-" for c in document.number)
    label = "".join(c if c.isalnum() or c in "-_." else "-" for c in version.label)
    response["Content-Disposition"] = (
        f'attachment; filename="{number or "document"}-version-{label}-reading-'
        f'{stamp:%Y%m%d-%H%M%S}.csv"'
    )
    return response


# ------------------------------------------------------------------------------ assignments


def _named(assignment):
    assignment.name = reading.target_name(assignment)
    assignment.kind = reading.target_kind(assignment)
    return assignment


KIND_ORDER = ("team", "role", "person")


def assigned(document):
    """The document's assignments in effect, teams first, then roles, then people, each with its
    name and kind."""
    rows = reading.active_assignments(document).select_related("team", "person", "added_by")
    if document.laboratory_id is not None:
        members = reading.laboratory_members(document.laboratory_id)
        rows = rows.annotate(person_here=Exists(members.filter(user_id=OuterRef("person_id"))))
    found = []
    for assignment in rows:
        assignment.outside_laboratory = document.laboratory_id is not None and (
            (assignment.team_id and assignment.team.laboratory_id != document.laboratory_id)
            or (assignment.person_id and not assignment.person_here)
        )
        found.append(_named(assignment))
    found.sort(key=lambda assignment: (KIND_ORDER.index(assignment.kind), assignment.pk))
    return found


@login_required
@_form_reading
def reading_assign(request, pk):
    def success(result):
        assignment, asked = result
        people = {person for found in asked.values() for person in found}
        if not people:
            return "Assigned for reading. Nobody new is asked to read a version now."
        count = len(people)
        return f"Assigned for reading. {count} {'person is' if count == 1 else 'people are'} asked."

    return _document_form(
        request,
        pk,
        form_class=AssignForm,
        form_kwargs=lambda d: {"document": d},
        title="Assign for reading",
        submit_label="Assign",
        initial=lambda d: {},
        apply=lambda d, data: reading.assign(
            actor=request.user,
            document=d,
            expected_revision=data["expected_revision"],
            team=data.get("team"),
            person=data.get("person"),
            role=data.get("role") or "",
            reason=data["reason"],
        ),
        success=success,
        available=reading.assign_refusal,
        template="documents/reading_assign.html",
        carry=_unseen_assignments(request),
        extra=lambda d: {
            # Who it is assigned to, for those who see the Reading panel (supervisors and
            # approvers of its type) as they stand in this reading.
            "assigned": assigned(d) if _sees_reading(request, d) else None,
            "current": _in_effect(d),
        },
        say_unavailable=True,
    )


def _unseen_assignments(request):
    """For a form drawn again: when its reader no longer sees the document's Reading panel, drop
    every message the save got, which may say who is or was assigned (assigned already, removed
    already); the form then says only why it is no longer offered."""

    def carry(form, document):
        if isinstance(form, AssignForm):
            form.configure_targets(document)
        if not _sees_reading(request, document):
            form._errors = ErrorDict()

    return carry


def _sees_reading(request, document):
    """Whether the account the page is drawn for (the request's user, as the current reading
    read it) sees the Reading panel of `document`."""
    return selectors.reads_every_version(request.user, document)


def _in_effect(document):
    found = services.in_effect_version(document, services.laboratory_today())
    return found


@login_required
@_form_reading
def reading_remove(request, pk, assignment_pk):
    def assignment_of(document):
        found = (
            ReadingAssignment.objects.select_related("team", "person")
            .filter(document=document, pk=assignment_pk)
            .first()
        )
        if found is None:
            raise Http404("No such assignment.")
        return _named(found)

    def available(document):
        # Whether it was removed already is a fact of the Reading panel: a reader who no longer
        # sees the panel is told only that supervisors manage documents.
        if not _sees_reading(request, document):
            return ""
        return reading.ALREADY_REMOVED if assignment_of(document).removed_at is not None else ""

    return _document_form(
        request,
        pk,
        form_class=RemoveAssignmentForm,
        title="Remove assignment",
        submit_label="Remove assignment",
        initial=lambda d: {},
        apply=lambda d, data: reading.remove_assignment(
            actor=request.user,
            document=d,
            assignment_id=assignment_pk,
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        ),
        success="Assignment removed. Requests already made stay on record.",
        available=available,
        template="documents/reading_remove.html",
        extra=lambda d: (
            {"assignment": assignment_of(d), "shows_name": True}
            if _sees_reading(request, d)
            # Not even looked up for a reader who no longer sees the Reading panel.
            else {"assignment": None, "shows_name": False}
        ),
        destructive=True,
        say_unavailable=True,
        carry=_unseen_assignments(request),
    )


# ------------------------------------------------------------------------------ the document page


def page_context(user, document, current, versions, reads_every, manages):
    """What the document's page shows of reading: the reader's own request on the version in
    effect; for those who read every version, the assignments and, for each version that took
    effect, how its requests stand."""
    today = services.laboratory_today()
    own = None
    if current is not None:
        own = reading.own_request(user, current)
        if own is not None:
            own.status = reading.request_status(own, today)
    context = {
        "own_request": own,
        "reading_rows": [],
        "assigned": [],
        "can_assign": False,
    }
    if not reads_every:
        return context
    context["assigned"] = assigned(document)
    context["can_assign"] = manages and not reading.assign_refusal(document)
    took_effect = [version for version in versions if version.effective_from is not None]
    requests = list(
        reading.with_standing(
            ReadingRequest.objects.filter(version__document=document)
        ).select_related("version")
    )
    rows = []
    for version in took_effect:
        mine = [request for request in requests if request.version_id == version.pk]
        for request in mine:
            request.status = reading.request_status(request, today)
        rows.append({"version": version, "counts": reading.counts(mine), "asked": len(mine)})
    context["reading_rows"] = rows
    return context
