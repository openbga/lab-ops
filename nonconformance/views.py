"""Staff pages of the nonconformance module: the two lists, the record page and its action forms,
and opening a record from a complaint ticket.

Every view starts from nonconformance.selectors (staff only; 404 while the module is off) and
every change goes through nonconformance.services, which checks the role, the record's state and
its revision again under lock. A page and its form are drawn from one reading of the record: the
hidden expected_revision is the revision of the record the page shows, and a refused save shows
the service's message with the input kept. Tickets are read only through
desk.selectors.staff_requests, so a ticket the reader may not open is never shown or linked.
Messages are fixed text, and saving redirects to the record's address only: nothing typed into a
record reaches a message or a redirect. The words typed into a list's search go into its address,
as on every list (docs/product.md, "Nonconformance and corrective action").

What a person types in a form is kept when a session limit signs them out (accounts.kept), under
a key naming the form and its record (_key), with the revision the form posts. A form page opened
with GET is drawn in one reading (_drawn_in_reading) and takes that copy before it decides what to
draw: a copy typed against an earlier revision is drawn with that revision like a form posted from
an earlier reading, also where the form is no longer offered, so its save is refused as changed
since with the typing kept. A page that is not drawn after all leaves the copy for a later visit.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import NON_FIELD_ERRORS, PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts import kept
from attachments import scanning
from attachments.downloads import file_response
from client_notices import selectors as notices
from client_notices.models import notice_number
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response
from core.models import AuditEvent
from core.modules import ModuleOff, is_enabled
from desk import services as desk_services
from desk.forms import person_name, ticket_revision
from desk.models import NUMBER_PREFIX as TICKET_PREFIX
from desk.models import ComplaintReview
from desk.permissions import is_supervisor
from desk.selectors import staff_requests
from equipment import selectors as equipment_access
from links.identifiers import url_on_system_host
from locations.quality import filter_laboratory

from . import capa_selectors, proficiency, progress, recurrence, selectors, services, signing
from .forms import (
    NO_PATIENT_DATA,
    NO_PATIENT_FILES,
    NO_PERSON_LINKS,
    SHOW_CLOSED,
    SHOW_MINE,
    SHOW_OPEN,
    SHOW_OVERDUE,
    SHOW_UNOWNED,
    ActionFilter,
    ActionForm,
    CloseForm,
    DetailsForm,
    EffectivenessForm,
    FilesForm,
    FinishActionForm,
    ImpactForm,
    InvestigationForm,
    LinkRecordForm,
    LinkTicketForm,
    NonconformanceCreateForm,
    NonconformanceFilter,
    OpenFromComplaintForm,
    OwnerForm,
    ReasonForm,
    RelationForm,
    StatusForm,
    WithdrawFileForm,
)
from .models import (
    CLOSABLE_RESULTS,
    NUMBER_PREFIX,
    ActionStatus,
    Capa,
    CapaDecision,
    ClientNotice,
    CorrectiveAction,
    Effectiveness,
    ExternalLink,
    FileDownload,
    Impact,
    LinkRole,
    Nonconformance,
    NonconformanceCapaDecision,
    NonconformanceClosing,
    RecordFile,
    RecurrenceDecision,
    Severity,
    Source,
    Status,
)

LIST_TITLE = "Nonconformances"
ACTIONS_TITLE = "Corrective actions"
NO_TICKET = "No ticket with that number you can open."
STATUS_ORDER = [Status.OPEN, Status.INVESTIGATING, Status.CORRECTIVE_ACTION]
STATUS_ORDER += [Status.VERIFICATION, Status.CLOSED]
SEVERITY_ORDER = [Severity.MINOR, Severity.MAJOR, Severity.CRITICAL]


def _rank(field, order):
    return Case(
        *[When(**{field: value}, then=Value(rank)) for rank, value in enumerate(order)],
        default=Value(len(order)),
        output_field=IntegerField(),
    )


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _record_or_404(user, pk, with_action_counts=False):
    """The record, read once for the page and its form (404 while the module is off). With
    `with_action_counts`, its open, done and cancelled actions are counted in the same statement
    (open_action_count, done_action_count, cancelled_action_count)."""
    records = selectors.staff_nonconformances(user)
    if with_action_counts:
        records = records.annotate(
            **{
                f"{status}_action_count": Count("actions", filter=Q(actions__status=status))
                for status in ActionStatus.values
            }
        )
    record = (
        records.select_related(
            "laboratory",
            "owner",
            "raised_by",
            "external_origin__reference__link__system",
            "closed_by",
            "impact_recorded_by",
            "client_told_by",
            "effectiveness_checked_by",
        )
        .filter(pk=pk)
        .first()
    )
    if record is None:
        raise Http404("No such nonconformance.")
    return record


def _record_url(nc):
    return reverse("nonconformance:detail", args=[nc.pk])


def _crumbs(nc, title):
    return [
        (LIST_TITLE, reverse("nonconformance:list")),
        (nc.number, _record_url(nc)),
        (title, None),
    ]


WORK_REFUSAL = "The owner or a supervisor works this nonconformance."


def _key(*parts):
    """The key what a session limit keeps of a form is kept under (accounts.kept): the form and
    the records it belongs to, by id ("nc-12-edit", "nc-12-action-4-done"). No record content."""
    return "-".join(["nc", *(str(part) for part in parts)])


class _NotDrawn(Exception):
    """A form page opened with GET that is not drawn after all (it sends the reader back to the
    record): its reading ends with the take of kept typing rolled back (_drawn_in_reading)."""

    def __init__(self, response):
        super().__init__()
        self.response = response


def _drawn_in_reading(view):
    """A form page opened with GET is drawn in one reading (core.concurrency.one_reading) with the
    account read in it: the record, the reader's access and the copy of kept typing the form takes
    (accounts.kept.take) come from one moment, and a page that is not drawn after all (a refusal,
    or _NotDrawn's redirect) rolls the take back, so the copy waits for a later visit. A POST is
    handled as before: the service opens its own transaction, inside the request's where the
    deployment asks for one (ATOMIC_REQUESTS)."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method == "POST":
            if connection.settings_dict.get("ATOMIC_REQUESTS"):
                with transaction.atomic():
                    return view(request, *args, **kwargs)
            return view(request, *args, **kwargs)
        try:
            # The savepoint rolls the take back also inside a transaction already (a test).
            with one_reading(), transaction.atomic():
                reading_account(request)
                return view(request, *args, **kwargs)
        except _NotDrawn as left:
            return left.response

    return transaction.non_atomic_requests(wrapped)


def _take(request, key):
    """The copy of what a session limit kept of the form `key`, taken for a page opened with GET
    (accounts.kept.take; None for a POST, a dialog's load, or when none is held)."""
    return kept.take(request, key) if key and request.method == "GET" else None


def _typed_earlier(taken, current):
    """Whether a taken copy was typed against an earlier revision than `current`."""
    revision = taken.revision if taken is not None else None
    return revision is not None and 1 <= revision < current


_TAKE = object()  # _form_response: take the form's copy now


def _form_response(
    request,
    nc,
    form,
    *,
    title,
    submit_label,
    apply,
    success,
    destructive=False,
    notes=(),
    template="nonconformance/action_form.html",
    extra=None,
    unavailable="",
    allowed=True,
    refusal="",
    gone="",
    keep="",
    taken=_TAKE,
    url=None,
    stale=None,
    base=None,
):
    """Render and handle one action form of the record page (the shared form dialog; a page
    without script). `nc` is the one reading the form was drawn from; a refused save shows the
    service's message on the form with the input kept. `unavailable` is why the record's current
    state makes the change impossible (from the same reading): the form is then not offered, and
    opening it returns to the record with that reason (a POST is still decided by the service).

    `allowed` is whether the reader may make this change on this reading; otherwise `refusal` is
    the 403's reason. A form posted from an earlier reading of the record (a revision below this
    one) is shown again with the stale-record message and the input kept, even when this reading
    no longer allows the change: whoever drew it may have been the owner then. Any other posted
    revision (none, not a number, a later one) is decided here. `gone` is the message when the
    service finds what the form concerns no longer there for the reader (a linked ticket out of
    reach): the form is shown again with that message and nothing of it. `extra` may be a
    callable, evaluated when the form is drawn, so a refusal draws only what the reader may still
    read. A service refusing the reader as a staff member (deactivated, no role left) answers 403;
    the module switched off answers 404.

    `keep` is the form's key for what a session limit keeps of it (_key). A page opened with GET
    takes that copy first (`taken`, when the view took it already): one typed against an earlier
    revision is drawn with that revision, like a form posted from an earlier reading, also where
    this reading no longer allows or offers the change; any other copy only where the form is
    drawn anyway. A page not drawn leaves the copy (_drawn_in_reading).

    `url` is the page the form belongs to (the nonconformance's by default) and `stale` the
    message for a form drawn from an earlier reading (services.STALE by default): the CAPA pages
    (capa_views) pass their own, with their cancel_url and crumbs in `extra`. `base` (a callable)
    is what the form's page always shows of the record it belongs to (its own record, cancel_url
    and crumbs), drawn under `extra` and also when `gone` leaves out everything else."""
    url = url or _record_url(nc)
    stale = stale or services.STALE
    if taken is _TAKE:
        taken = _take(request, keep)
    earlier = _typed_earlier(taken, nc.revision)
    extra = _with_kept(request, form, keep, taken, extra)
    if not allowed:
        if _posted_earlier(request, nc.revision):
            form.is_valid()
            form.add_error(None, stale)
            return _render_form(
                request, nc, form, title, submit_label, destructive, notes, template, extra
            )
        if earlier:
            return _render_form(
                request, nc, form, title, submit_label, destructive, notes, template, extra
            )
        raise PermissionDenied(refusal)
    if unavailable and request.method != "POST" and not earlier:
        messages.info(request, unavailable)
        raise _NotDrawn(redirect(url))
    if request.method == "POST" and form.is_valid():
        try:
            target = apply(form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:  # the record changed hands since the page was drawn
            if not _still_staff(request.user):
                raise
            form.add_error(None, str(exc))
        except ModuleOff:
            raise
        except Http404:
            if not gone:
                raise
            # What the form concerned is out of the reader's reach now: say so, keep the input,
            # and draw nothing of it again (only the page's own record, `base`; the notes, which
            # may describe it, are left out).
            form.add_error(None, gone)
            extra = _with_kept(request, form, keep, None, base or {})
            notes = ()
        else:
            messages.success(request, success)
            # An `apply` may name the page to go to next as a string (a record it created).
            return redirect(target if isinstance(target, str) else url)
    elif request.method == "POST" and _posted_earlier(request, nc.revision):
        # Invalid and drawn from an earlier reading: completing the fields alone cannot make it
        # saveable, so it says so too.
        form.add_error(None, stale)
    return _render_form(request, nc, form, title, submit_label, destructive, notes, template, extra)


def _posted_earlier(request, current):
    """Whether a POST carries the revision of an earlier reading: a whole number below `current`."""
    if request.method != "POST":
        return False
    posted = whole_number(request.POST.get("expected_revision"))
    return posted is not None and 1 <= posted < current  # revisions start at 1


def _still_staff(user):
    """Whether the account, read now, is still an active staff account with a role."""
    from accounts.models import User
    from accounts.roles import ROLES, has_role

    current = User.objects.filter(pk=user.pk, is_active=True, client__isnull=True).first()
    return current is not None and has_role(current, *ROLES)


def _with_kept(request, form, keep, taken, extra):
    """`extra` (a dict or a callable), evaluated when the form is drawn, with `kept`: what a
    session limit keeps of the form (accounts.kept.prepare), worked out before its fields are
    drawn, so that a copy given back is drawn in them with the revision it was typed against."""

    def drawn():
        values = extra() if callable(extra) else extra
        contents = kept.prepare(request, form, keep, taken=taken) if keep else None
        return {**(values or {}), "kept": contents}

    return drawn


def _render_form(request, nc, form, title, submit_label, destructive, notes, template, extra):
    if callable(extra):
        extra = extra()
    extra = extra or {}
    response = render(
        request,
        template,
        {
            "page_title": title,
            "nc": nc,
            "form": form,
            "submit_label": submit_label,
            "destructive": destructive,
            "notes": notes,
            # The nonconformance's own, unless the caller names the page the form belongs to.
            "cancel_url": extra["cancel_url"] if "cancel_url" in extra else _record_url(nc),
            "crumbs": extra["crumbs"] if "crumbs" in extra else _crumbs(nc, title),
            **extra,
        },
    )
    add_never_cache_headers(response)  # a refused page shows what was typed again
    return response


class Closing:
    """One reading of a record for its closing page (_closing_response): the record, what closing
    it would sign (facts) and its checksum with the signer as the page names them (digest), why it
    cannot close now for this reader (unavailable, "" when it can), whether the reader is a
    supervisor (allowed) and the record's page (url)."""

    def __init__(
        self,
        *,
        record,
        facts,
        signer,
        unavailable,
        allowed,
        url,
        hidden=None,
        changed=signing.SIGNED_CHANGED,
    ):
        self.record, self.facts, self.signer = record, facts, signer
        self.hidden, self.changed = hidden or {}, changed
        self.digest = signing.facts_digest(facts, signer)
        self.unavailable, self.allowed, self.url = unavailable, allowed, url


def _file_scans(files):
    """Current availability, kept outside the signed facts and their checksum."""
    return {file.pk: scanning.state(file) for file in files}


def _closing_response(
    request, read, *, form_class, close, stale, refusal, success, keep, template, context
):
    """The closing page of a CAPA or a nonconformance, from a page that shows exactly what the
    closing signs (`read`: a Closing from one reading). The form carries the record's revision and
    the checksum of what it shows; `close(record, data, proof, request_ref)` closes the
    record as that reading drew it, and the service refuses a signing of anything else. A signing
    posted from an earlier reading, of a record that can no longer close, or of what no longer
    matches what the page would show now, is refused before its password is checked, and the page
    is drawn again from a new reading with the closing note kept, so signing again signs what the
    page then shows.

    A reader who is not a supervisor gets 403, except for a form posted from an earlier reading or
    given back by a session limit (`keep`): it is drawn with the stale message (or, for a copy of
    this revision, why they may not sign) and nothing to sign, so the note can be copied. Any
    revision posted other than this reading's is refused as stale before the password is
    checked. A record that cannot close now sends a page opened with GET back to
    the record with the reason, unless a kept copy is given back: it is drawn with the reason and
    nothing to sign (or, typed against an earlier revision of a record that can close, with that
    revision, so its signing is refused as changed since with the note kept). `context(state)`
    adds the template's own values."""
    user = request.user
    posting = request.method == "POST"
    state = read()
    taken = _take(request, keep)
    earlier = _posted_earlier(request, state.record.revision) or _typed_earlier(
        taken, state.record.revision
    )
    # Any revision posted other than this reading's (an earlier one, none, or one a kept copy
    # could not tell) is refused before the password is checked.
    other_revision = posting and (
        whole_number(request.POST.get("expected_revision")) != state.record.revision
    )

    def current_fields():
        return {**_revision(state.record), "shown_digest": state.digest, **state.hidden}

    def signing_form(data=None, *, initial):
        form = form_class(data, request=request, initial=initial)
        return form.bind_history(
            form.history_family, state.record.pk, kinds=getattr(form, "history_kinds", None)
        )

    form = signing_form(request.POST if posting else None, initial=current_fields())
    unavailable, refused = state.unavailable, ""
    if not state.allowed:
        if posting:
            form.refused()
        if not earlier and taken is None:
            raise PermissionDenied(refusal)
        # Their own typing, given back or posted, is drawn so it can be copied: nothing to sign.
        refused = stale if earlier else refusal
        unavailable = unavailable or refused
    elif unavailable and not posting and not earlier and taken is None:
        messages.info(request, unavailable)
        raise _NotDrawn(redirect(state.url))
    elif posting and (other_revision or unavailable):
        form.refused()
        refused = stale if other_revision else unavailable
    elif posting and any(request.POST.get(key) != value for key, value in state.hidden.items()):
        form.refused()
        refused = state.changed
    elif posting and request.POST.get("shown_digest", "") != state.digest:
        form.refused()
        refused = signing.SIGNED_CHANGED
    elif posting and form.check_signing():
        try:
            close(
                state.record,
                form.cleaned_data,
                form.proof,
                getattr(request, "request_id", "") or "",
            )
        except ValidationError as exc:
            changed = {stale, signing.SIGNED_CHANGED, state.changed}
            if changed & set(exc.messages):
                refused = next(message for message in exc.messages if message in changed)
                state = read()
                unavailable = state.unavailable
            else:
                _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            # No longer theirs to sign (a role taken away meanwhile): no signing is offered.
            refused = unavailable = str(exc)
        except ModuleOff:
            raise
        else:
            messages.success(request, success(state) if callable(success) else success)
            return redirect(state.url)
    if refused and posting:
        # Drawn again from the latest reading, with the note typed: what is signed next is what
        # the page now shows.
        initial = current_fields()
        if state.hidden:
            # Keep the posted revision of an action until the operator reopens it.
            # Redisplay its evidence from one reading, even alongside a field error.
            data = request.POST.copy()
            data["shown_digest"] = state.digest
            for name, value in state.hidden.items():
                data[name] = value
            form = signing_form(data, initial=initial)
            form.is_valid()
            form.add_error(None, refused)
        else:
            form = signing_form(
                initial={
                    **initial,
                    "note": request.POST.get("note", ""),
                    "reason": request.POST.get("reason", ""),
                }
            )
    contents = kept.prepare(request, form, keep, taken=taken) if keep else None
    response = render(
        request,
        template,
        {
            "form": form,
            "kept": contents,
            "refused": refused,
            "unavailable": unavailable,
            "facts": state.facts,
            "signer": state.signer,
            "cancel_url": state.url,
            **context(state),
        },
    )
    add_never_cache_headers(response)
    return response


def _revision(nc):
    return {"expected_revision": nc.revision}


def _closed(nc):
    """Why an open record's change is unavailable now: "" unless it is closed."""
    return services.CLOSED if nc.is_closed else ""


def _finished(nc, action):
    if nc.is_closed:
        return services.CLOSED
    return "" if action.status == ActionStatus.OPEN else "This action is already finished."


# ------------------------------------------------------------------------------ lists


NC_COLUMNS = {
    "laboratory": "laboratory__name",
    "number": "pk",
    "title": "title",
    "status": "status_rank",
    "severity": "severity_rank",
    "source": "source",
    "owner": "owner__first_name",
    "raised_at": "raised_at",
    "overdue": "has_overdue_actions",
}


def _nc_refine(user):
    def refine(queryset, cleaned):
        queryset = filter_laboratory(queryset, cleaned.get("laboratory"))
        # The search also finds a record by a linked record's identifier (selectors.matching).
        queryset = selectors.matching(queryset, cleaned.get("q"))
        show = cleaned.get("show") or SHOW_OPEN
        if show == SHOW_OPEN:
            return selectors.active(queryset)
        if show == SHOW_MINE:
            return selectors.mine(selectors.active(queryset), user)
        if show == SHOW_UNOWNED:
            return selectors.active(queryset).filter(owner__isnull=True)
        if show == SHOW_CLOSED:
            return queryset.filter(status=Status.CLOSED)
        return queryset

    return refine


def nonconformance_list_query(user, today):
    records = (
        selectors.with_action_counts(selectors.staff_nonconformances(user), today)
        .select_related("owner", "laboratory")
        .annotate(
            status_rank=_rank("status", STATUS_ORDER),
            severity_rank=_rank("severity", SEVERITY_ORDER),
        )
    )
    return {
        "queryset": records,
        "form_class": NonconformanceFilter,
        "search_fields": (),  # in refine: number, title, area or a linked record's identifier
        "filter_fields": {"status": "status", "severity": "severity", "source": "source"},
        "refine": _nc_refine(user),
    }


@login_required
def nonconformance_list(request):
    user = request.user
    return list_response(
        request,
        **nonconformance_list_query(user, selectors.laboratory_today()),
        columns=NC_COLUMNS,
        default_sort="-raised_at",
        template="nonconformance/nonconformance_list.html",
        title=LIST_TITLE,
        inline=("show", "status", "severity"),
        more=("source", "laboratory"),
        placeholder="Number, title, area or linked record",
    )


ACTION_COLUMNS = {
    "laboratory": "nonconformance__laboratory__name",
    "number": "nonconformance_id",
    "description": "description",
    "assignee": "assignee__first_name",
    "due_on": "due_on",
    "status": "status",
}


def _action_refine(user, today=None):
    def refine(queryset, cleaned):
        queryset = filter_laboratory(
            queryset, cleaned.get("laboratory"), field="nonconformance__laboratory"
        )
        show = cleaned.get("show") or SHOW_OPEN
        if show == SHOW_OPEN:
            return queryset.filter(status=ActionStatus.OPEN)
        if show == SHOW_MINE:
            return queryset.filter(status=ActionStatus.OPEN, assignee=user)
        if show == SHOW_OVERDUE:
            return selectors.overdue(queryset, today)
        return queryset

    return refine


def action_list_query(user, today=None):
    """The corrective actions list's query for `user`, as its page passes it to list_response and
    a dashboard row to core.lists.list_rows. `today`: the laboratory's day its Overdue view counts
    by, the one the page's due pills are drawn with."""
    return {
        "queryset": selectors.staff_actions(user).select_related(
            "nonconformance__laboratory", "assignee"
        ),
        "form_class": ActionFilter,
        "search_fields": ("nonconformance__number", "description"),
        "filter_fields": {"status": "status"},
        "refine": _action_refine(user, today),
    }


@login_required
def action_list(request):
    user = request.user
    today = selectors.laboratory_today()  # one day for the Overdue view and the due pills
    return list_response(
        request,
        **action_list_query(user, today),
        columns=ACTION_COLUMNS,
        default_sort="due_on",
        template="nonconformance/action_list.html",
        title=ACTIONS_TITLE,
        inline=("show", "status", "laboratory"),
        placeholder="Nonconformance number or action",
        extra={"today": today},
    )


# ------------------------------------------------------------------------------ the record page

HISTORY_TITLES = {
    "nonconformance.raised": "Raised",
    "nonconformance.updated": "Details edited",
    "nonconformance.owner_changed": "Owner changed",
    "nonconformance.investigation_recorded": "Investigation recorded",
    "nonconformance.impact_recorded": "Impact on reported results recorded",
    "nonconformance.status_changed": "Status changed",
    "nonconformance.effectiveness_recorded": "Effectiveness check recorded",
    "nonconformance.effectiveness_cleared": "Effectiveness check cleared",
    "nonconformance.closed": "Closed",
    "nonconformance.reopened": "Reopened",
    services.EQUIPMENT_LINKED: "Equipment linked",
    services.EQUIPMENT_UNLINKED: "Equipment link removed",
    "nonconformance.ticket_linked": "Ticket linked",
    "nonconformance.ticket_unlinked": "Linked ticket removed",
    "nonconformance.file_added": "File added",
    "nonconformance.file_withdrawn": "File withdrawn",
    "nonconformance.record_linked": "Record linked",
    "nonconformance.record_unlinked": "Linked record removed",
    "nonconformance.relation_added": "Nonconformance linked",
    "nonconformance.relation_removed": "Linked nonconformance removed",
    "nonconformance.capa_linked": "Linked to a CAPA",
    "nonconformance.capa_unlinked": "Removed from a CAPA",
    "nonconformance.capa_decision_recorded": "CAPA decision recorded",
    "nonconformance.capa_decision_cleared": "CAPA decision cleared",
    "nonconformance.possible_recurrence": "Marked as a possible recurrence",
    "nonconformance.recurrence_decided": "Recurrence decision recorded",
    "corrective_action.added": "Action added",
    "corrective_action.updated": "Action edited",
    "corrective_action.done": "Action marked done",
    "corrective_action.cancelled": "Action cancelled",
}
# Coded values only: free text in the snapshots (what happened, notes) is never shown here.
CODED = {
    "status": ("Status", {**dict(Status.choices), **dict(ActionStatus.choices)}),
    "severity": ("Severity", dict(Severity.choices)),
    "source": ("Source", dict(Source.choices)),
    "impact": ("Decision on reported results", dict(Impact.choices)),
    "client_notice": ("Client told", dict(ClientNotice.choices)),
    "effectiveness": ("Effectiveness", dict(Effectiveness.choices)),
    "due_on": ("Due date", {}),
    "capa_decision": ("CAPA decision", dict(CapaDecision.choices)),
}
PEOPLE = {"owner": "Owner", "assignee": "Person"}


def _coded(names, value):
    """A coded value as the page names it; a cleared one is "Not recorded"."""
    if value in ("", None):
        return "Not recorded"
    return names.get(value, value)


TICKET_EVENTS = ("nonconformance.ticket_linked", "nonconformance.ticket_unlinked")
FILE_EVENTS = ("nonconformance.file_added", "nonconformance.file_withdrawn")
RECORD_EVENTS = ("nonconformance.record_linked", "nonconformance.record_unlinked")
RELATION_EVENTS = ("nonconformance.relation_added", "nonconformance.relation_removed")
CAPA_EVENTS = ("nonconformance.capa_linked", "nonconformance.capa_unlinked")
RECURRENCE_EVENTS = ("nonconformance.possible_recurrence", "nonconformance.recurrence_decided")
RECURRENCE_LABELS = dict(RecurrenceDecision.choices)
ROLE_LABELS = dict(LinkRole.choices)


def _relation_detail(nc, values, numbers):
    """How a link between two nonconformances reads on `nc`'s page: "Recurrence of NC-000001",
    "Recurred in NC-000007" or "Related to NC-000003"."""
    earlier, later = values.get("earlier_id"), values.get("later_id")
    other = numbers.get(earlier if later == nc.pk else later, "")
    if values.get("kind") != "recurrence":
        return f"Related to {other}"
    return f"Recurrence of {other}" if later == nc.pk else f"Recurred in {other}"


def _history(user, nc, actions, equipment):
    """The record's audit events and those of its actions, oldest first, as history items
    and progress stages. The
    linking or removal of a ticket the reader may not open now is left out entirely, its reason
    included, like the ticket itself (selectors.linked_tickets)."""
    from accounts.models import User

    action_ids = [str(action.pk) for action in actions]
    events = list(
        AuditEvent.objects.filter(
            Q(object_type="nonconformance.nonconformance", object_id=str(nc.pk))
            | Q(object_type="nonconformance.correctiveaction", object_id__in=action_ids)
        )
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    ticket_ids = {
        (event.after or event.before or {}).get("request_id")
        for event in events
        if event.action in TICKET_EVENTS
    }
    readable = set(
        staff_requests(user)
        .filter(pk__in=[i for i in ticket_ids if i])
        .values_list("pk", flat=True)
    )
    events = [
        event
        for event in events
        if event.action not in TICKET_EVENTS
        or (event.after or event.before or {}).get("request_id") in readable
    ]
    person_ids = {
        data.get(key)
        for event in events
        for data in (event.before or {}, event.after or {})
        for key in PEOPLE
        if data.get(key)
    }
    people = {user.pk: person_name(user) for user in User.objects.filter(pk__in=person_ids)}
    # A file event names the file as the Files panel does: a file never changes after it is
    # added, so its name is the one the event was about.
    file_ids = {
        (event.after or event.before or {}).get("file_id")
        for event in events
        if event.action in FILE_EVENTS
    }
    file_names = dict(
        RecordFile.objects.filter(nonconformance=nc, pk__in=[i for i in file_ids if i]).values_list(
            "pk", "original_name"
        )
    )
    # A linked record is named by its link as it reads now (type and label); a linked
    # nonconformance by its number, which never changes.
    record_ids = {
        (event.after or event.before or {}).get("external_link_id")
        for event in events
        if event.action in RECORD_EVENTS
    }
    records = {
        row.pk: f"{row.link.get_record_type_display()} {row.link.display_label}"
        for row in ExternalLink.objects.filter(
            nonconformance=nc, pk__in=[i for i in record_ids if i]
        ).select_related("link")
    }
    other_ids = {
        values.get(key)
        for event in events
        if event.action in RELATION_EVENTS
        for values in (event.after or event.before or {},)
        for key in ("earlier_id", "later_id")
    }
    numbers = dict(
        Nonconformance.objects.filter(pk__in=[i for i in other_ids if i]).values_list(
            "pk", "number"
        )
    )
    # A CAPA is named by its number, which never changes.
    capa_ids = {
        (event.after or event.before or {}).get("capa_id")
        for event in events
        if event.action in CAPA_EVENTS
    }
    capa_numbers = dict(
        Capa.objects.filter(pk__in=[i for i in capa_ids if i]).values_list("pk", "number")
    )
    items = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        detail = ""
        if event.action in services.EQUIPMENT_EVENTS:
            reference = equipment.get((after or before).get("equipment_link_id"))
            if reference is None:
                continue
            detail = reference.asset.number
        changes = []
        if before:  # a change: the coded values it moved, before and after
            for key, (label, names) in CODED.items():
                if key in after and before.get(key) != after[key]:
                    changes.append(
                        (label, _coded(names, before.get(key)), _coded(names, after[key]))
                    )
            old_notice, new_notice = before.get("notice_evidence"), after.get("notice_evidence")
            if old_notice != new_notice:
                changes.append(
                    (
                        "Client notice number",
                        notice_number(old_notice) if old_notice else "Not recorded",
                        notice_number(new_notice) if new_notice else "Not recorded",
                    )
                )
            for key, label in PEOPLE.items():
                if key in after and before.get(key) != after[key]:
                    old = people.get(before.get(key), "Nobody")
                    changes.append((label, old, people.get(after[key], "Nobody")))
        if event.action in FILE_EVENTS:
            detail = file_names.get((after or before).get("file_id"), "")
        if event.action in RECORD_EVENTS:
            values = after or before
            detail = records.get(values.get("external_link_id"), "")
            if role := ROLE_LABELS.get(values.get("role")):
                detail = f"{detail} ({role})" if detail else role
        if event.action in RELATION_EVENTS:
            detail = _relation_detail(nc, after or before, numbers)
        if event.action in CAPA_EVENTS:
            detail = capa_numbers.get((after or before).get("capa_id"), "")
        if event.action in RECURRENCE_EVENTS:
            detail = f"Of {after.get('capa_number', '')}"
            decision = RECURRENCE_LABELS.get(after.get("decision"), "")
            detail = f"{detail}: {decision}" if decision else detail
        if event.action == "nonconformance.closed" and type(after.get("closing")) is int:
            detail = f"Signed closing {after['closing']}"
        if event.object_type == "nonconformance.correctiveaction":
            values = after or before
            person = people.get(values.get("assignee"), "")
            detail = f"Action due {values.get('due_on', '')}" + (f", {person}" if person else "")
        items.append(
            {
                "title": HISTORY_TITLES.get(event.action, event.action),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": detail,
            }
        )
    return items, progress.stages(nc, events)


@login_required
def nonconformance_detail(request, pk):
    """The record page, drawn in one reading (core.concurrency.one_reading) with the account read
    in it: the record, its actions, linked tickets, files and history, and what the reader may do,
    all come from one moment, so a file listed as current is never shown withdrawn in History
    (not under ATOMIC_REQUESTS, which this project does not use: docs/architecture.md)."""
    with one_reading():
        reading_account(request)
        return _detail_page(request, pk)


def _detail_page(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    # Each form opened from this page carries the record's revision as it stands when the form is
    # opened: anything changed after that is refused as stale by the service, never saved over.
    actions = list(nc.actions.select_related("assignee", "finished_by"))
    today = timezone.localdate()
    closed = nc.is_closed
    work = not closed and services.can_work(user, nc)
    supervisor = is_supervisor(user)
    open_actions = [action for action in actions if action.status == ActionStatus.OPEN]
    overdue_count = sum(1 for action in open_actions if action.due_on < today)
    overdue_label = (
        f"{overdue_count} overdue action{'s' if overdue_count != 1 else ''}"
        if overdue_count and not closed
        else ""
    )
    for action in actions:
        is_open = not closed and action.status == ActionStatus.OPEN
        action.can_change = is_open and work
        action.can_finish = is_open and services.can_finish_action(user, nc, action)
    links = list(selectors.linked_tickets(user, nc))
    for link in links:
        link.can_remove = work and link.request_id != nc.source_request_id
    files = list(selectors.files(nc))
    external_links = list(selectors.external_links(nc))
    for row in external_links:
        row.url_on_host = bool(row.link.url) and url_on_system_host(
            row.link.url, row.link.system.base_url
        )
    relations = selectors.related_records(nc)
    opened_from = (
        staff_requests(user).filter(pk=nc.source_request_id).first()
        if nc.source_request_id
        else None
    )
    capa_links = list(capa_selectors.capas_of(nc))
    # The audit findings it answers, while the internal audits module is on.
    from internal_audits import assessment_links
    from internal_audits.selectors import answering_links

    audit_findings = answering_links(request, nc=nc)
    external_findings = assessment_links.answering_links(request, nc=nc)
    try:
        proficiency_event = (
            proficiency.staff_events(user).filter(nonconformance=nc).only("pk").first()
        )
    except PermissionDenied:
        proficiency_event = None
    # The closed CAPAs whose recurrence watch marked it (nonconformance.recurrence).
    marks = list(recurrence.marks_of_nc(nc))
    for mark in marks:
        mark.can_decide = mark.is_waiting and recurrence.can_decide(user, mark.watch.capa)
    closings = signing.closings(
        NonconformanceClosing.objects.filter(nonconformance=nc),
        services.SIGNED_RECORD,
        nc.pk,
        "nonconformance",
    )
    decision = NonconformanceCapaDecision.objects.filter(nonconformance=nc).first()
    capa_decision = decision.decision if decision is not None else ""
    close_refusal = (
        services.close_refusal(user, nc, len(open_actions), capa_decision)
        if supervisor and not closed
        else ""
    )
    can_close = supervisor and not closed and not close_refusal
    in_verification = nc.status == Status.VERIFICATION
    if closed:
        next_step = "reopen" if supervisor else ""
    elif can_close:
        next_step = "close"
    elif work and in_verification and nc.effectiveness not in CLOSABLE_RESULTS:
        next_step = "effectiveness"
    elif work:
        next_step = "status"
    else:
        next_step = ""
    equipment = {}
    equipment_links = None
    if is_enabled("equipment") and equipment_access.can_read(user):
        # Removed references remain available to history by their immutable number.
        equipment = {
            link.pk: link for link in nc.equipment_links.select_related("asset", "added_by")
        }
        equipment_links = [link for link in equipment.values() if link.removed_at is None]
    history, stages = _history(user, nc, actions, equipment)
    toc = [
        ("progress-heading", "Progress"),
        ("details-heading", "Details"),
        ("work-summary-heading", "Work summary"),
        ("investigation-heading", "Investigation"),
        ("impact-heading", "Impact on reported results"),
        ("records-heading", f"Linked records ({len(external_links)})"),
        ("actions-heading", f"Actions ({len(actions)})"),
        ("tickets-heading", f"Linked tickets ({len(links)})"),
        *(
            [("equipment-heading", f"Linked equipment ({len(equipment_links)})")]
            if equipment_links is not None
            else []
        ),
        ("related-heading", f"Related nonconformances ({len(relations)})"),
        ("files-heading", f"Files ({len(files)})"),
        ("capa-heading", f"CAPA ({len(capa_links)})"),
        *(
            [("audit-findings-heading", f"Audit findings ({len(audit_findings)})")]
            if audit_findings
            else []
        ),
        *(
            [("external-findings-heading", f"External findings ({len(external_findings)})")]
            if external_findings
            else []
        ),
        *([("recurrence-heading", f"Possible recurrence ({len(marks)})")] if marks else []),
        ("effectiveness-heading", "Effectiveness check"),
        ("closing-heading", "Closing"),
        ("history-heading", "History"),
    ]
    return render(
        request,
        "nonconformance/nonconformance_detail.html",
        {
            "page_title": f"{nc.number} {nc.title}",
            "proficiency_event": proficiency_event,
            "evidence_number": notice_number(nc.notice_evidence_id)
            if nc.notice_evidence_id
            else "",
            "evidence": notices.staff_notices(user)
            .filter(pk=nc.notice_evidence_id)
            .values("pk", "withdrawal")
            .first()
            if nc.notice_evidence_id
            else None,
            "nc": nc,
            "actions": actions,
            "open_count": len(open_actions),
            "done_count": sum(1 for action in actions if action.status == ActionStatus.DONE),
            "overdue_count": overdue_count,
            "overdue_label": overdue_label,
            "today": today,
            "links": links,
            "equipment_links": equipment_links,
            "external_links": external_links,
            "no_systems": _no_systems() if work else "",
            "records_empty": (
                "Link the orders, samples, reports or lots it concerns or that were reviewed."
                if work
                else "Its owner or a supervisor links records while it is open."
            ),
            "relations": relations,
            "relations_empty": (
                "Link a related nonconformance, or the earlier one this repeats."
                if work
                else "Its owner or a supervisor links other nonconformances while it is open."
            ),
            "files": files,
            "file_scans": _file_scans(files),
            "files_empty": (
                "Add photos, printouts, logs or reports that show what happened or what was done."
                if work
                else "Its owner or a supervisor adds files while it is open."
            ),
            "opened_from": opened_from,
            "capa_links": capa_links,
            "marks": marks,
            "audit_findings": audit_findings,
            "external_findings": external_findings,
            "closings": closings,
            "capa_decision": decision if capa_decision else None,
            "can_work": work,
            "is_supervisor": supervisor,
            "is_closed": closed,
            "in_verification": in_verification,
            "close_refusal": close_refusal,
            "next_step": next_step,
            "has_own_actions": any(action.can_finish for action in actions),
            "history": history,
            "stages": stages,
            "closing_hint": progress.closing_hint(
                nc,
                user=user,
                supervisor=supervisor,
                close_refusal=close_refusal,
                open_count=len(open_actions),
                overdue_label=overdue_label,
                decision=capa_decision,
            ),
            "toc": toc,
        },
    )


# ------------------------------------------------------------------------------ raising a record


@login_required
@_drawn_in_reading
def nonconformance_create(request):
    user = request.user
    selectors.staff_nonconformances(user)  # staff only; 404 while the module is off
    # A supervisor chooses an owner. A posted owner is kept on the form even if the poster is no
    # longer a supervisor, so the service refuses it with the input kept rather than dropping it.
    can_choose_owner = is_supervisor(user) or bool(request.POST.get("owner"))
    form = NonconformanceCreateForm(request.POST or None, can_choose_owner=can_choose_owner)
    list_url = reverse("nonconformance:list")
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            nc = services.raise_nonconformance(
                actor=user,
                title=data["title"],
                laboratory=data["laboratory"],
                description=data["description"],
                source=data["source"],
                severity=data["severity"],
                area=data["area"],
                containment=data["containment"],
                owner=data.get("owner"),
            )
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"Nonconformance {nc.number} raised.{_marked(nc)}")
            return redirect(_record_url(nc))
    # What a session limit kept of the form, given back on a page opened with GET (accounts.kept).
    contents = kept.prepare(request, form, _key("new"))
    response = render(
        request,
        "nonconformance/nonconformance_form.html",
        {
            "page_title": "New nonconformance",
            "form": form,
            "kept": contents,
            "submit_label": "Raise nonconformance",
            "cancel_url": list_url,
            "crumbs": [(LIST_TITLE, list_url), ("New nonconformance", None)],
        },
    )
    add_never_cache_headers(response)
    return response


def _marked(nc):
    """What a page says after raising `nc` when a recurrence watch marked it: the CAPAs' numbers."""
    numbers = list(recurrence.marks_of_nc(nc).values_list("watch__capa__number", flat=True))
    if not numbers:
        return ""
    return (
        f" It may be a recurrence of {', '.join(numbers)}: the CAPA's owner or a supervisor "
        "records whether it is one."
    )


@login_required
@_drawn_in_reading
def from_ticket(request, pk):
    """Open the nonconformance of a complaint ticket (its assignee or a supervisor). Nothing of the
    ticket is copied: the record is readable by every staff role, the ticket may not be."""
    user = request.user
    records = selectors.staff_nonconformances(user)  # staff only; 404 while the module is off
    ticket = staff_requests(user).filter(pk=pk).first()
    posted = request.method == "POST"
    # What a session limit kept of this form (accounts.kept), with the ticket's revision it was
    # typed against: taken first, as it decides what is drawn; a page not drawn leaves it.
    key = _key("from-ticket", pk)
    taken = _take(request, key) if ticket is not None else None
    earlier = ticket is not None and _typed_earlier(taken, ticket.revision)
    # A form posted from an earlier reading of the ticket (a lower revision) is answered by the
    # service (stale, already opened, no longer a complaint, no longer yours) with the input kept,
    # while the reader may still open the ticket; this reading decides only the rest. A copy kept
    # from such a form is drawn with that revision in the same way, its save answered alike.
    stale = ticket is not None and (_posted_earlier(request, ticket.revision) or earlier)
    if ticket is None or not (ticket.is_complaint or stale):
        raise Http404("No such complaint.")
    if not (is_supervisor(user) or user.pk == ticket.assignee_id or stale):
        raise PermissionDenied("The assignee or a supervisor records the complaint.")
    ticket_url = reverse("desk:request-detail", args=[ticket.pk])
    existing = records.filter(source_request=ticket).first()
    if existing is not None and not posted and not earlier:
        messages.info(request, "This complaint already has a nonconformance.")
        raise _NotDrawn(redirect(_record_url(existing)))
    review = ComplaintReview.objects.filter(request=ticket).first()
    if request.method != "POST" and not earlier and desk_services.review_counts(ticket, review):
        messages.info(
            request,
            "This complaint has been reviewed; its record no longer changes. Raise a "
            "nonconformance and link the ticket instead.",
        )
        raise _NotDrawn(redirect(ticket_url))
    form = OpenFromComplaintForm(
        request.POST or None, initial={"expected_revision": ticket_revision(request, ticket)}
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            nc = services.open_from_complaint(
                actor=user,
                request=ticket,
                expected_revision=data["expected_revision"],
                title=data["title"],
                laboratory=data["laboratory"],
                description=data["description"],
                severity=data["severity"],
                area=data["area"],
                containment=data["containment"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            form.add_error(None, str(exc))
        except ModuleOff:
            raise
        except Http404:  # the ticket left the reader's reach meanwhile
            raise Http404("No such complaint.") from None
        else:
            messages.success(request, f"Nonconformance {nc.number} opened.{_marked(nc)}")
            return redirect(_record_url(nc))
    elif posted and _posted_earlier(request, ticket.revision):
        # Invalid and drawn from an earlier reading of the ticket: completing the fields alone
        # cannot make it saveable, so it says so too (as _form_response does for a record).
        form.add_error(None, desk_services.STALE)
    title = "Open nonconformance"
    contents = kept.prepare(request, form, key, taken=taken)
    response = render(
        request,
        "nonconformance/nonconformance_form.html",
        {
            "page_title": title,
            "form": form,
            "kept": contents,
            "ticket": ticket,
            "submit_label": title,
            "cancel_url": ticket_url,
            "crumbs": [
                ("Tickets", reverse("desk:request-list")),
                (ticket.number, ticket_url),
                (title, None),
            ],
        },
    )
    add_never_cache_headers(response)
    return response


# ------------------------------------------------------------------------------ working a record


@login_required
@_drawn_in_reading
def nonconformance_edit(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = DetailsForm(
        request.POST or None,
        initial={
            **_revision(nc),
            "title": nc.title,
            "laboratory": nc.laboratory_id,
            "description": nc.description,
            "source": nc.source,
            "severity": nc.severity,
            "area": nc.area,
        },
    )

    def apply(data):
        services.update_details(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title=f"Edit {nc.number}",
        submit_label="Save changes",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Details saved.",
        keep=_key(nc.pk, "edit"),
        notes=(NO_PATIENT_DATA,),
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def nonconformance_owner(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = OwnerForm(request.POST or None, initial={**_revision(nc), "owner": nc.owner_id})
    title = "Change owner" if nc.owner_id else "Choose owner"

    def apply(data):
        services.set_owner(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title=title,
        submit_label=title,
        apply=apply,
        allowed=is_supervisor(user),
        refusal="A supervisor chooses the owner.",
        success="Owner saved.",
        keep=_key(nc.pk, "owner"),
        notes=("The owner works the record with the supervisors and cannot close it.",),
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def nonconformance_status(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = StatusForm(request.POST or None, current=nc.status, initial=_revision(nc))

    def apply(data):
        services.change_status(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Change status",
        submit_label="Change status",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Status changed.",
        keep=_key(nc.pk, "status"),
        extra={"current_status": nc.get_status_display()},
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def nonconformance_investigation(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = InvestigationForm(
        request.POST or None,
        initial={
            **_revision(nc),
            "containment": nc.containment,
            "root_cause": nc.root_cause,
            "similar_cases": nc.similar_cases,
        },
    )

    def apply(data):
        services.record_investigation(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Record investigation",
        submit_label="Save investigation",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Investigation saved.",
        keep=_key(nc.pk, "investigation"),
        notes=(NO_PATIENT_DATA,),
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def nonconformance_impact(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = ImpactForm(
        request.POST or None,
        manage_notices=notices.can_manage(user),
        initial={
            **_revision(nc),
            "impact": nc.impact,
            "impact_assessment": nc.impact_assessment,
            "client_notice": nc.client_notice,
            "client_told_on": nc.client_told_on,
            "client_told_how": nc.client_told_how,
            "client_told_by": nc.client_told_by_id,
            "notice_evidence": notice_number(nc.notice_evidence_id)
            if nc.notice_evidence_id
            else "",
        },
    )

    def apply(data):
        if "notice_evidence" not in request.POST:
            data.pop("notice_evidence", None)
        elif "notice_evidence" not in data:
            raise PermissionDenied("Only a client notice manager can change notice evidence.")
        services.record_impact(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Record impact",
        submit_label="Save impact",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Impact on reported results saved.",
        keep=_key(nc.pk, "impact"),
        notes=(NO_PATIENT_DATA,),
        template="nonconformance/impact_form.html",
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def nonconformance_effectiveness(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = EffectivenessForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        services.record_effectiveness(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Record effectiveness",
        submit_label="Record effectiveness",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Effectiveness check recorded.",
        keep=_key(nc.pk, "effectiveness"),
        notes=(
            "Effective needs every action done or cancelled. Not effective keeps the record "
            "open: add actions or move it back.",
        ),
        unavailable=_closed(nc)
        or (
            ""
            if nc.status == Status.VERIFICATION
            else "Move it to Verification before checking effectiveness."
        ),
    )


def _closing_reading(user, pk):
    """The record and what closing it would sign, from one reading (inside the page's own on
    GET): its actions counted in the same statement."""
    from accounts.models import User

    with one_reading():
        nc = _record_or_404(user, pk, with_action_counts=True)
        decision = NonconformanceCapaDecision.objects.filter(nonconformance=nc).first()
        facts = services.closing_facts(nc)
        signer = User.objects.get(pk=user.pk)
        unavailable = services.close_refusal(
            user, nc, nc.open_action_count, decision.decision if decision is not None else ""
        )
    return Closing(
        record=nc,
        facts=facts,
        signer=signer,
        unavailable=unavailable,
        allowed=is_supervisor(user),
        url=_record_url(nc),
    )


@login_required
@_drawn_in_reading
def nonconformance_close(request, pk):
    """Close the record and sign the closing (a supervisor who is not its owner): the page shows
    exactly what is signed (services.closing_facts) and _closing_response handles the signing."""
    user = request.user
    title = "Close nonconformance"

    def close(nc, data, proof, request_ref):
        services.close(
            actor=user,
            nc=nc,
            expected_revision=data["expected_revision"],
            note=data["note"],
            proof=proof,
            shown_digest=data["shown_digest"],
            request_ref=request_ref,
        )

    return _closing_response(
        request,
        lambda: _closing_reading(user, pk),
        form_class=CloseForm,
        close=close,
        stale=services.STALE,
        refusal="A supervisor closes a nonconformance.",
        success="Nonconformance closed and signed.",
        keep=_key(pk, "close"),
        template="nonconformance/nc_close.html",
        context=lambda state: {
            "page_title": title,
            "nc": state.record,
            "submit_label": "Sign and close",
            "file_scans": _file_scans(selectors.files(state.record)),
            "crumbs": _crumbs(state.record, title),
        },
    )


@login_required
@_drawn_in_reading
def nonconformance_reopen(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = ReasonForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        services.reopen(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Reopen nonconformance",
        submit_label="Reopen nonconformance",
        apply=apply,
        allowed=is_supervisor(user),
        refusal="A supervisor reopens a nonconformance.",
        success="Nonconformance reopened.",
        keep=_key(nc.pk, "reopen"),
        notes=(
            "It returns to Investigating. Its signed closing stays on the record, and its "
            "effectiveness check in the history.",
        ),
        unavailable=services.reopen_refusal(user, nc),
    )


# ------------------------------------------------------------------------------ actions


@login_required
@_drawn_in_reading
def action_add(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = ActionForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        services.add_action(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Add action",
        submit_label="Add action",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Action added.",
        keep=_key(nc.pk, "action-add"),
        unavailable=_closed(nc),
    )


def _record_and_action(user, pk, action_pk):
    """(record, action) read together in one statement, so the form's revision and the action it
    shows come from the same moment (staff only; 404 while the module is off)."""
    records = selectors.staff_nonconformances(user)
    action = (
        CorrectiveAction.objects.filter(
            pk=action_pk, nonconformance_id=pk, nonconformance__in=records
        )
        .select_related("assignee", "nonconformance", "nonconformance__owner")
        .first()
    )
    if action is None:
        raise Http404("No such action.")
    return action.nonconformance, action


@login_required
@_drawn_in_reading
def action_edit(request, pk, action_pk):
    user = request.user
    nc, action = _record_and_action(user, pk, action_pk)
    form = ActionForm(
        request.POST or None,
        initial={
            **_revision(nc),
            "description": action.description,
            "assignee": action.assignee_id,
            "due_on": action.due_on,
        },
    )

    def apply(data):
        services.update_action(actor=user, nc=nc, action=action, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Edit action",
        submit_label="Save changes",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Action saved.",
        keep=_key(nc.pk, "action", action.pk, "edit"),
        notes=(
            "A due date already past may stay as it is; a new one is today or later. Changing "
            "an action clears a recorded effectiveness check.",
        ),
        unavailable=_finished(nc, action),
    )


def _finish(request, pk, action_pk, *, done):
    user = request.user
    nc, action = _record_and_action(user, pk, action_pk)
    form = FinishActionForm(request.POST or None, done=done, initial=_revision(nc))
    title = "Mark done" if done else "Cancel action"

    def apply(data):
        services.finish_action(actor=user, nc=nc, action=action, done=done, **data)

    return _form_response(
        request,
        nc,
        form,
        title=title,
        submit_label=title,
        apply=apply,
        allowed=(
            services.can_finish_action(user, nc, action) if done else services.can_work(user, nc)
        ),
        refusal=(
            "Its assignee, the owner or a supervisor marks an action done."
            if done
            else "The owner or a supervisor cancels an action."
        ),
        success="Action marked done." if done else "Action cancelled.",
        keep=_key(nc.pk, "action", action.pk, "done" if done else "cancel"),
        destructive=not done,
        extra={"action": action},
        unavailable=_finished(nc, action),
    )


@login_required
@_drawn_in_reading
def action_done(request, pk, action_pk):
    return _finish(request, pk, action_pk, done=True)


@login_required
@_drawn_in_reading
def action_cancel(request, pk, action_pk):
    return _finish(request, pk, action_pk, done=False)


# ------------------------------------------------------------------------------ linked tickets


def _ticket_number(raw):
    """The ticket number typed (REQ-000123, req-123 or 123) in its stored form, or None."""
    digits = (raw or "").strip().upper().removeprefix(TICKET_PREFIX).lstrip("0")
    number = whole_number(digits)
    return f"{TICKET_PREFIX}{number:06d}" if number else None


@login_required
@_drawn_in_reading
def ticket_link(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = LinkTicketForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        number = _ticket_number(data["ticket"])
        # Only a ticket the reader may open now; any other number gets the same answer.
        ticket = staff_requests(user).filter(number=number).first() if number else None
        if ticket is None:
            raise ValidationError({"ticket": NO_TICKET})
        try:
            services.link_ticket(
                actor=user,
                nc=nc,
                expected_revision=data["expected_revision"],
                request=ticket,
                reason=data["reason"],
            )
        except ModuleOff:
            raise
        except Http404:  # left the reader's reach since it was found
            raise ValidationError({"ticket": NO_TICKET}) from None

    return _form_response(
        request,
        nc,
        form,
        title="Add ticket",
        submit_label="Add ticket",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Ticket linked.",
        keep=_key(nc.pk, "ticket-link"),
        notes=("The ticket's timeline records the link.",),
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def ticket_unlink(request, pk, link_pk):
    user = request.user
    selectors.staff_nonconformances(user)  # staff only; 404 while the module is off
    # What a session limit kept of this form (accounts.kept), taken first: a copy typed before the
    # link was removed is drawn like that form's POST.
    key = _key(pk, "link", link_pk, "remove")
    taken = _take(request, key)
    # The link and its record in one statement: the form's revision and the ticket it names come
    # from the same moment, and only a ticket the reader may open now. A link removed since a
    # form was drawn is still found for that form's POST, so its reason is kept with a message.
    links = selectors.linked_tickets(
        user, pk, include_removed=request.method == "POST" or taken is not None
    )
    link = (
        links.filter(pk=link_pk).select_related("nonconformance", "nonconformance__owner").first()
    )
    if link is None:
        raise Http404("No such linked ticket.")
    nc = link.nonconformance
    drawn_before = _posted_earlier(request, nc.revision) or _typed_earlier(taken, nc.revision)
    if link.removed_at is not None and not drawn_before:
        raise Http404("No such linked ticket.")  # only a form drawn before its removal
    form = ReasonForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        if link.removed_at is not None:
            raise ValidationError("This ticket is no longer linked to this record.")
        services.unlink_ticket(actor=user, nc=nc, link=link, **data)

    def preview():
        # Drawn again only while the reader may still open the ticket.
        readable = selectors.linked_tickets(user, pk, include_removed=True).filter(pk=link_pk)
        return {"link": link} if readable.exists() else {}

    return _form_response(
        request,
        nc,
        form,
        title="Remove linked ticket",
        submit_label="Remove ticket",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        gone="That ticket is no longer linked or no longer open to you.",
        success="Linked ticket removed.",
        destructive=True,
        notes=("The link stays in the history with your reason.",),
        extra=preview,
        keep=key,
        taken=taken,
        unavailable=_closed(nc)
        or (
            "The complaint it was opened from stays linked."
            if link.request_id == nc.source_request_id
            else ""
        ),
    )


# ------------------------------------------------------------------------------ linked records


RECORD_GONE = "This record is no longer linked to this nonconformance."


def _no_systems():
    """Why no record can be linked now: "" while an external system takes new links."""
    from links.models import ExternalSystem

    if ExternalSystem.objects.filter(is_active=True).exists():
        return ""
    return (
        "No external system takes new links. An administrator sets them up under External systems."
    )


@login_required
@_drawn_in_reading
def record_link(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = LinkRecordForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        services.link_record(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Link a record",
        submit_label="Link record",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Record linked.",
        keep=_key(nc.pk, "record-link"),
        notes=(NO_PERSON_LINKS,),
        unavailable=_closed(nc) or _no_systems(),
    )


def _record_and_external(user, pk, link_pk):
    """(record, linked record) read together in one statement, so the form's revision and the
    record it names come from the same moment (staff only; 404 while the module is off)."""
    records = selectors.staff_nonconformances(user)
    external = (
        ExternalLink.objects.filter(pk=link_pk, nonconformance_id=pk, nonconformance__in=records)
        .select_related("nonconformance", "nonconformance__owner", "link", "link__system")
        .first()
    )
    if external is None:
        raise Http404("No such linked record.")
    return external.nonconformance, external


@login_required
@_drawn_in_reading
def record_unlink(request, pk, link_pk):
    user = request.user
    # What a session limit kept of this form (accounts.kept), taken first: a copy typed before the
    # record was removed is drawn like that form's POST.
    key = _key(pk, "record", link_pk, "remove")
    taken = _take(request, key)
    nc, external = _record_and_external(user, pk, link_pk)
    drawn_before = _posted_earlier(request, nc.revision) or _typed_earlier(taken, nc.revision)
    if external.removed_at is not None and not drawn_before:
        raise Http404("No such linked record.")  # only a form drawn before its removal
    form = ReasonForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        if external.removed_at is not None:
            raise ValidationError(RECORD_GONE)
        services.unlink_record(actor=user, nc=nc, external_link=external, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Remove linked record",
        submit_label="Remove record",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        gone=RECORD_GONE,
        success="Linked record removed.",
        destructive=True,
        notes=("The link stays in the history with your reason.",),
        extra={"external": external},
        keep=key,
        taken=taken,
        unavailable=_closed(nc),
    )


# ------------------------------------------------------------------------------ related records

NO_RECORD = "No nonconformance with that number."


def _nc_number(raw):
    """The nonconformance number typed (NC-000123, nc-123 or 123) in its stored form, or None."""
    digits = (raw or "").strip().upper().removeprefix(NUMBER_PREFIX).lstrip("0")
    number = whole_number(digits)
    return f"{NUMBER_PREFIX}{number:06d}" if number else None


@login_required
@_drawn_in_reading
def relation_add(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = RelationForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        number = _nc_number(data["other"])
        other = (
            selectors.staff_nonconformances(user).filter(number=number).first() if number else None
        )
        if other is None:
            # Drawn from an earlier reading, it says so too: correcting the number alone cannot
            # make it saveable.
            stale = (
                {NON_FIELD_ERRORS: [services.STALE]}
                if _posted_earlier(request, nc.revision)
                else {}
            )
            raise ValidationError({"other": NO_RECORD, **stale})
        services.add_relation(
            actor=user,
            nc=nc,
            expected_revision=data["expected_revision"],
            other=other,
            relation=data["relation"],
            reason=data["reason"],
        )

    return _form_response(
        request,
        nc,
        form,
        title="Link a nonconformance",
        submit_label="Link nonconformance",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Nonconformance linked.",
        keep=_key(nc.pk, "relation-add"),
        notes=("Both records list the link, and both histories record it.",),
        unavailable=_closed(nc),
    )


@login_required
@_drawn_in_reading
def relation_remove(request, pk, relation_pk):
    user = request.user
    key = _key(pk, "relation", relation_pk, "remove")
    taken = _take(request, key)
    # The link and its record in one statement: the form's revision and the link it names come
    # from the same moment. A link removed since a form was drawn is still found for that form's
    # POST, so its reason is kept with a message.
    nc, relation = selectors.related_record(user, pk, relation_pk)
    if relation is None:
        raise Http404("No such linked nonconformance.")
    drawn_before = _posted_earlier(request, nc.revision) or _typed_earlier(taken, nc.revision)
    if relation.removed_at is not None and not drawn_before:
        raise Http404("No such linked nonconformance.")  # only a form drawn before its removal
    form = ReasonForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        if relation.removed_at is not None:
            raise ValidationError("These nonconformances are no longer linked.")
        services.remove_relation(actor=user, nc=nc, relation=relation, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Remove linked nonconformance",
        submit_label="Remove link",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        gone="These nonconformances are no longer linked.",
        success="Linked nonconformance removed.",
        destructive=True,
        notes=("Both records keep the link in their history, with your reason.",),
        extra={"relation": relation},
        keep=key,
        taken=taken,
        unavailable=_closed(nc),
    )


# ------------------------------------------------------------------------------ files


@login_required
@_drawn_in_reading
def files_add(request, pk):
    user = request.user
    nc = _record_or_404(user, pk)
    form = FilesForm(request.POST or None, request.FILES or None, initial=_revision(nc))

    def apply(data):
        services.add_files(actor=user, nc=nc, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Add files",
        submit_label="Add files",
        apply=apply,
        allowed=services.can_work(user, nc),
        refusal=WORK_REFUSAL,
        success="Saved to the record's files.",
        keep=_key(nc.pk, "files-add"),
        notes=(
            NO_PATIENT_FILES,
            "A file is kept as added: it cannot be changed or deleted. A supervisor can withdraw "
            "it with a reason.",
        ),
        extra={"multipart": True},
        unavailable=_closed(nc),
    )


def _record_and_file(user, pk, file_pk):
    """(record, file) read together in one statement, so the form's revision and the file it
    shows come from the same moment (staff only; 404 while the module is off)."""
    records = selectors.staff_nonconformances(user)
    record_file = (
        RecordFile.objects.filter(pk=file_pk, nonconformance_id=pk, nonconformance__in=records)
        .select_related("nonconformance", "nonconformance__owner", "added_by")
        .first()
    )
    if record_file is None:
        raise Http404("No such file.")
    return record_file.nonconformance, record_file


@login_required
@_drawn_in_reading
def file_withdraw(request, pk, file_pk):
    user = request.user
    nc, record_file = _record_and_file(user, pk, file_pk)
    form = WithdrawFileForm(request.POST or None, initial=_revision(nc))

    def apply(data):
        services.withdraw_file(actor=user, nc=nc, record_file=record_file, **data)

    return _form_response(
        request,
        nc,
        form,
        title="Withdraw file",
        submit_label="Withdraw file",
        apply=apply,
        allowed=is_supervisor(user),
        refusal=services.FILE_WITHDRAWER,
        success="File withdrawn.",
        destructive=True,
        keep=_key(nc.pk, "file", record_file.pk, "withdraw"),
        extra={"record_file": record_file},
        unavailable=(
            "This file was already withdrawn." if record_file.withdrawn_at is not None else ""
        ),
    )


@never_cache
@login_required
@require_GET
def file_download(request, pk, file_pk):
    """Download one of a record's files (attachments.downloads). The account, its role and the
    file, withdrawn or not, are read in one reading, so the decision and the bytes sent agree. Each
    download is recorded (FileDownload), never with the file's name or content."""
    try:
        with one_reading():
            account = reading_account(request)
            record_file = selectors.readable_file(account, pk, file_pk)
            data = selectors.file_bytes(record_file)
    except RecordFile.DoesNotExist as error:
        raise Http404("No such file.") from error
    # Recorded with the answer (core.access.keep): not written when the answer fails, and the file
    # is not sent when the record cannot be written.
    access.keep(
        request,
        FileDownload(
            account_id=account.pk,
            nonconformance_id=record_file.nonconformance_id,
            file_id=record_file.pk,
            request_ref=getattr(request, "request_id", "") or "",
        ),
    )
    return file_response(
        data,
        content_type=record_file.content_type,
        size=record_file.size,
        filename=record_file.download_name,
    )


DOWNLOADS_REFUSAL = "Who downloaded a nonconformance's files is for supervisors."


@never_cache
@login_required
@require_GET
def file_downloads(request, pk):
    """Who downloaded the record's files (supervisors): each download, newest first, a fixed 25
    per page. The role, the record and the downloads come from one reading."""
    with one_reading():
        account = reading_account(request)
        nc = _record_or_404(account, pk)
        if not is_supervisor(account):
            raise PermissionDenied(DOWNLOADS_REFUSAL)
        # Every page of one reading is drawn as of the first: the pager's links carry `upto`, never
        # beyond the newest download now (0: as of before the first).
        newest = selectors.newest_download(nc)
        upto = whole_number(request.GET.get("upto"))
        upto = newest if upto is None else min(upto, newest)
        query = request.GET.copy()
        query["upto"] = str(upto)
        request.GET = query
        return render(
            request,
            "nonconformance/file_downloads.html",
            {
                "page_title": f"Who downloaded the files of {nc.number}",
                "nc": nc,
                "page_obj": selectors.downloads_page(nc, request.GET.get("page"), upto),
                "record_url": _record_url(nc),
                "crumbs": _crumbs(nc, "Who downloaded its files"),
            },
        )
