"""Staff pages of the controlled documents module: the list, a document's page, its forms and the
download of a version's file.

Every view starts from documents.selectors (a laboratory role; 404 while the module is off) and
every change goes through documents.services, which holds the acting account, locks the document
and checks its revision again. A page, and a form opened with GET, is drawn in one reading of the
database with the account read in it (core.concurrency.one_reading), on one laboratory day
(services.one_day), so the facts it shows, the controls it offers and the revision its form posts
come from one moment. A refused save shows the service's message with the input kept; a form
refused as stale is drawn again with the document as it now stands and its current revision, so
sending it again applies to what it then shows. Messages are fixed text, and a save redirects to
the document's address only.
"""

import csv
import io
from datetime import date
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import NON_FIELD_ERRORS, PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Case, IntegerField, Value, When
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts import confirmation
from accounts.roles import ROLES, has_role, roles_and_capabilities
from attachments import scanning
from attachments.downloads import file_response
from core import lab_profile, signing, signing_policy, signoffs
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lists import list_response, narrow
from core.models import AuditEvent
from core.modules import ModuleOff
from dataimport.importing import FORMULA_STARTS
from locations import quality

from . import selectors, services
from .forms import (
    READING_YES,
    SHOW_ALL,
    SHOW_APPROVE,
    SHOW_CURRENT,
    SHOW_DUE,
    SHOW_OVERDUE,
    SHOW_RETIRED,
    SHOW_REVIEW,
    SHOW_UPCOMING,
    ApproveForm,
    DocumentFilter,
    DocumentForm,
    RetireForm,
    ReturnForm,
    ReviewForm,
    ReviewPeriodForm,
    RevisionForm,
    ScheduleForm,
    VersionForm,
    WithdrawForm,
)
from .models import (
    READING_LABELS,
    STATUS_LABELS,
    DocumentType,
    Review,
    ReviewOutcome,
    Version,
    VersionState,
)

LIST_TITLE = "Controlled documents"
NOT_YOURS = "You can no longer make this change to this version."
STATUS_TONES = {
    "draft": "neutral",
    "in_review": "progress",
    "withdrawn": "neutral",
    "approved": "info",
    "scheduled": "info",
    "effective": "success",
    "retired": "neutral",
}
HISTORY_TITLES = {
    "document.created": "Document added",
    "document.edited": "Details edited",
    "document.retired": "Document retired",
    "document.version_added": "Version uploaded",
    "document.version_submitted": "Version sent for approval",
    "document.version_approved": "Version approved and signed",
    "document.version_returned": "Version returned and signed",
    "document.version_withdrawn": "Version withdrawn",
    "document.version_scheduled": "Effective date set",
    "document.review_period_set": "Review period changed",
    "document.reviewed": "Version reviewed and signed",
    "document.reading_assigned": "Assigned for reading",
    "document.reading_unassigned": "Assignment for reading removed",
    "document.reading_asked": "People asked to read",
}
OUTCOME_LABELS = dict(ReviewOutcome.choices)
# The most rows one export of the master list holds.
EXPORT_LIMIT = 10_000


# ------------------------------------------------------------------------------ helpers


def _form_reading(view=None, *, signing_form=False):
    """A form page opened with GET is drawn in one reading with the account read in it; a form
    sent runs in the request's transaction where the deployment asks for one (ATOMIC_REQUESTS),
    and its service decides with the account as it holds it. Signing keeps its preview, factor
    checks and mutation in separate transactions so the preview never holds a record lock ahead
    of the acting account."""

    if view is None:
        return lambda function: _form_reading(function, signing_form=signing_form)

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method == "POST":
            if not signing_form and connection.settings_dict.get("ATOMIC_REQUESTS"):
                with transaction.atomic():
                    return view(request, *args, **kwargs)
            return view(request, *args, **kwargs)
        with one_reading(), services.one_day():
            reading_account(request)
            return view(request, *args, **kwargs)

    return transaction.non_atomic_requests(wrapped)


def _errors(form, exc):
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            target = name if name in form.fields and name != "expected_revision" else None
            for error in errors:
                form.add_error(target, error)
    else:
        for message in exc.messages:
            form.add_error(None, message)


def _still_staff(user):
    from accounts.models import User

    current = User.objects.filter(pk=user.pk, is_active=True, client__isnull=True).first()
    return current is not None and has_role(current, *ROLES)


def _document_or_404(user, pk):
    document = (
        selectors.staff_documents(user)
        .select_related("owner_team", "retired_by", "laboratory")
        .filter(pk=pk)
    ).first()
    if document is None:
        raise Http404("No such document.")
    return document


def _document_url(document):
    return reverse("documents:detail", args=[getattr(document, "pk", document)])


# The section's tab the document pages belong to (core.templatetags.navigation, "documents"):
# under a tabbed section the trail is Section › Tab › … (docs/ui-standards.md section 3, rule 5).
LIST_TAB = "Documents"


def _crumbs(document, title):
    return [
        (LIST_TITLE, None),
        (LIST_TAB, reverse("documents:list")),
        (document.number, _document_url(document)),
        (title, None),
    ]


def _render(request, template, context):
    response = render(request, template, context)
    add_never_cache_headers(response)  # a refused page shows what was typed again
    return response


def _posted_earlier(request, current):
    """Whether a POST carries the revision of an earlier reading: a whole number below
    `current`."""
    if request.method != "POST":
        return False
    posted = whole_number(request.POST.get("expected_revision"))
    return posted is not None and 1 <= posted < current


def _carry_revision(form, revision):
    """A form drawn again after a refusal posts the revision of the document as it now shows. When
    that is not the revision the form was sent with, the document changed since the form was
    drawn, so it says so (whatever else was refused): the values typed may no longer match it."""
    posted = whole_number(str(form.data.get("expected_revision", "")))
    if posted is not None and posted != revision and services.STALE not in form.non_field_errors():
        form.add_error(None, services.STALE)
    form.data = form.data.copy()
    form.data["expected_revision"] = str(revision)


def _carry_digest(form, shown, unavailable=""):
    """A signing form posts services.digest_shown of what it shows, the signer's name included.
    Drawn again after a refusal, it posts the digest of what it now shows; when that is not the
    one it was sent with, what it shows changed since it was drawn, so it says so (unless it
    already says the change is stale or no longer possible)."""
    if not form.is_bound:
        form.initial["shown_digest"] = shown
        return
    posted = str(form.data.get("shown_digest", "") or "")
    errors = form.non_field_errors()
    if (
        posted
        and posted != shown
        and not unavailable
        and services.STALE not in errors
        and services.SHOWN_CHANGED not in errors
    ):
        form.add_error(None, services.SHOWN_CHANGED)
    form.data = form.data.copy()
    form.data["shown_digest"] = shown
    form.data["signing_policy_revision"] = str(form.fields["signing_policy_revision"].initial)


def _account_now(user):
    """The account as it now stands: the request's user was read when the request began."""
    from accounts.models import User

    return User.objects.filter(pk=user.pk).first() or user


def _says_unavailable(form, unavailable):
    """The period form drawn again without its submit says why (`unavailable`), and not the stale
    message, which asks to try again."""
    errors = form.errors.get(NON_FIELD_ERRORS)
    if errors:
        errors.data = [e for e in errors.data if list(ValidationError(e)) != [services.STALE]]
    if unavailable not in form.non_field_errors():
        form.add_error(None, unavailable)


def _version_status(version, today):
    status = version.status(today)
    version.status_code = status
    version.status_label = STATUS_LABELS[status]
    version.status_tone = STATUS_TONES[status]
    return version


def _director(document):
    contact = (
        lab_profile.director(laboratory_id=document.laboratory_id)
        if document.laboratory_id is not None
        else lab_profile.director()
    )
    return contact if contact.is_recorded else None


def period_label(months):
    """A review period as the pages name it: "Every 24 months", "Every month", or "None"."""
    if not months:
        return "None"
    return "Every month" if months == 1 else f"Every {months} months"


def _reviewed(document, today):
    """`document` with its version in effect on `today` and its periodic review (selectors.
    with_current and with_review: current_id, current_label, current_from, last_review_on,
    last_review_outcome, next_review, review_code), read in one statement, with review_label and
    review_tone for the page."""
    found = selectors.with_review(
        selectors.with_current(type(document).objects.filter(pk=document.pk), today), today
    ).get()
    for name in (
        "current_id",
        "current_label",
        "current_from",
        "last_review_on",
        "last_review_outcome",
        "next_review",
        "review_code",
    ):
        setattr(document, name, getattr(found, name))
    document.review_label = selectors.REVIEW_LABELS.get(document.review_code, "")
    document.review_tone = selectors.REVIEW_TONES.get(document.review_code, "neutral")
    document.period_label = period_label(document.review_months)
    return document


# ------------------------------------------------------------------------------ the list


COLUMNS = {
    "number": "number",
    "title": "title",
    "doc_type": "doc_type",
    "owner_team": "owner_team__name",
    "laboratory": "laboratory__name",
    "version": "current_label",
    "effective": "effective_rank",
    "status": "status_rank",
    "last_review": "last_review_rank",
    "next_review": "review_rank",
}
SEARCH_FIELDS = ("number", "title")
FILTER_FIELDS = {"doc_type": "doc_type", "owner_team": "owner_team"}


def _refine(today, types, manages, user):
    def refine(queryset, cleaned):
        queryset = quality.filter_laboratory(queryset, cleaned.get("laboratory"))
        show = cleaned.get("show") or SHOW_CURRENT
        if show == SHOW_RETIRED:
            return queryset.filter(retired_on__lte=today)
        if show == SHOW_DUE:
            return selectors.review_due(queryset)
        if show == SHOW_OVERDUE:
            return queryset.filter(review_code=selectors.REVIEW_OVERDUE)
        if show == SHOW_UPCOMING:
            return queryset.filter(review_code=selectors.REVIEW_DUE)
        if show == SHOW_APPROVE:
            queryset = queryset.filter(has_review=True, doc_type__in=types)
            if signing_policy.is_independent("document_approval"):
                own = Version.objects.filter(state=VersionState.IN_REVIEW, created_by=user)
                queryset = queryset.exclude(created_by=user).exclude(
                    pk__in=own.values("document_id")
                )
            return queryset
        if show == SHOW_REVIEW:
            queryset = queryset.filter(has_review=True)
            return queryset if manages else queryset.filter(doc_type__in=types)
        if show == SHOW_ALL:
            return queryset
        return selectors.not_retired(queryset, today)

    return refine


def _listed(user, today):
    """Every document `user` reads, with what the list and the master list show of each on
    `today`: the version in effect, its approval as signed and its periodic review (selectors.
    with_current, with_review and with_approval), and the ranks the list sorts by."""
    every = selectors.staff_documents(user)
    documents = selectors.with_approval(
        selectors.with_review(selectors.with_current(every, today), today), today
    )
    return every, documents.select_related("owner_team", "laboratory").annotate(
        status_rank=Case(
            When(retired_on__lte=today, then=Value(2)),
            When(current_id__isnull=False, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
        # Undated documents sort as the oldest: last when the newest come first.
        effective_rank=Coalesce("current_from", Value(date.min)),
        last_review_rank=Coalesce("last_review_on", Value(date.min)),
    )


def document_list_query(user, today, types, manages):
    """The same periodic reviews and approval scope for the dashboard and the list."""
    _, documents = _listed(user, today)
    return {
        "queryset": documents,
        "form_class": DocumentFilter,
        "search_fields": SEARCH_FIELDS,
        "filter_fields": FILTER_FIELDS,
        "refine": _refine(today, types, manages, user),
    }


def _filter_query(request):
    """The list's search and filters as the request sent them, without its page, page size or
    sort: the master list export lists what this view of the list lists."""
    names = DocumentFilter.base_fields
    return urlencode([(k, v) for k, v in request.GET.items() if k in names and v])


@never_cache
@login_required
def document_list(request):
    """The list, drawn in one reading with the account read in it: the count, the rows and the
    controls come from one moment."""
    with one_reading(), services.one_day():
        user = reading_account(request)
        today = services.laboratory_today()
        _, capabilities = roles_and_capabilities(user)
        types = services.approvable_types(user, capabilities)
        manages = services.may_manage(user)
        listing = document_list_query(user, today, types, manages)
        query = _filter_query(request)
        return list_response(
            request,
            **listing,
            columns=COLUMNS,
            default_sort="number",
            template="documents/document_list.html",
            title=LIST_TITLE,
            inline=("show", "doc_type"),
            more=("owner_team", "laboratory"),
            placeholder="Number or title",
            extra={
                "today": today,
                "can_manage": manages,
                "review_types": set(DocumentType.values) if manages else types,
                "export_url": reverse("documents:master-list") + (f"?{query}" if query else ""),
                # A view that shows none while documents exist says none match it.
                **(
                    {
                        "empty_title": "No documents match",
                        "empty_body": "Nothing in this view matches. Show All to include retired "
                        "documents.",
                    }
                    if listing["queryset"].exists()
                    else {
                        "empty_title": "No documents yet",
                        "empty_body": "Supervisors add controlled documents here, including "
                        "instructions for clients.",
                    }
                ),
            },
        )


# ------------------------------------------------------------------------------ the master list


MASTER_HEADER = (
    "Number",
    "Title",
    "Type",
    "Owner team",
    "Status",
    "Version in effect",
    "Effective from",
    "Approved by",
    "Approved on",
    "Review period (months)",
    "Last review",
    "Last review outcome",
    "Next review",
    "Review status",
    "Retired from",
    "Approval meaning",
    "Approved at",
    "Reviewed by",
    "Review meaning",
    "Reviewed at",
    "Performing laboratory",
)
TYPE_LABELS = dict(DocumentType.choices)


# What a cell may start with, also after spaces, for a spreadsheet to read it as a formula or
# split it: the directory import's list (dataimport.importing.FORMULA_STARTS: = + - @, tab,
# carriage return and their full-width forms) and a line feed.
CELL_STARTS = (*FORMULA_STARTS, "\n")


def _cell(value):
    """A cell starting with one of CELL_STARTS, also after leading spaces or other white space
    (any white space but a tab, carriage return or line feed, which are among CELL_STARTS), is
    written with an apostrophe in front, which spreadsheets show as text (OWASP, CSV
    injection)."""
    text = "" if value is None else str(value)
    rest = text
    while rest and rest[0].isspace() and rest[0] not in "\t\r\n":
        rest = rest[1:]
    if text.startswith(CELL_STARTS) or rest.startswith(CELL_STARTS):
        return "'" + text
    return text


def _moment(value):
    if value is None:
        return ""
    return timezone.localtime(value, timezone.get_default_timezone()).isoformat(timespec="seconds")


def _day(value):
    return value.isoformat() if value else ""


def master_status(document, today):
    """Where the document stands on `today`, as the list's Status column names it."""
    if document.retired_on is not None and document.retired_on <= today:
        return "Retired"
    return "Effective" if document.current_id else "No version in effect"


def _master_csv(documents, today):
    out = io.StringIO()
    out.write("\ufeff")  # spreadsheets then read the file as UTF-8
    writer = csv.writer(out)
    writer.writerow(MASTER_HEADER)
    for document in documents:
        writer.writerow(
            [
                _cell(document.number),
                _cell(document.title),
                TYPE_LABELS.get(document.doc_type, document.doc_type),
                _cell(document.owner_team.name),
                master_status(document, today),
                _cell(document.current_label or ""),
                _day(document.current_from),
                _cell(document.current_approver or ""),
                _day(document.current_approved_on),
                document.review_months or "",
                _day(document.last_review_on),
                OUTCOME_LABELS.get(document.last_review_outcome, ""),
                _day(document.next_review),
                selectors.REVIEW_LABELS.get(document.review_code, ""),
                _day(document.retired_on),
                "Approved" if document.current_signed_at else "",
                _moment(document.current_signed_at),
                _cell(document.last_review_name),
                "Reviewed" if document.last_review_signed_at else "",
                _moment(document.last_review_signed_at),
                _cell(document.laboratory_label),
            ]
        )
    return out.getvalue()


@never_cache
@login_required
@require_GET
def master_list(request):
    """The master list as a CSV file: the documents the list's view sent with it lists (its
    search and filters), every one of them, by number, with the version in effect on the
    laboratory's day, its approval as signed and its periodic review. Drawn in one reading on one
    laboratory day, from what every staff role reads; a filter the list refuses returns to it."""
    # The file is named from the moment the reading starts, whose laboratory day the rows are
    # read on: a reading that passes midnight names the day of its rows.
    stamp = timezone.localtime(timezone.now(), timezone.get_default_timezone())
    with one_reading(), services.one_day(stamp.date()):
        user = reading_account(request)
        today = services.laboratory_today()
        _, capabilities = roles_and_capabilities(user)
        types = services.approvable_types(user, capabilities)
        manages = services.may_manage(user)
        _, documents = _listed(user, today)
        back = reverse("documents:list")
        query = _filter_query(request)
        data = request.GET.copy()
        data["q"] = data.get("q", "").strip()  # as the list reads it (core.grids.GridRequest)
        form = DocumentFilter(data)
        if not form.is_valid():
            return redirect(back + (f"?{query}" if query else ""))
        documents = narrow(
            documents,
            form.cleaned_data,
            search_fields=SEARCH_FIELDS,
            filter_fields=FILTER_FIELDS,
            refine=_refine(today, types, manages, user),
        ).order_by("number", "pk")
        rows = list(documents[: EXPORT_LIMIT + 1])
        if len(rows) > EXPORT_LIMIT:
            messages.error(
                request,
                f"An export holds at most {EXPORT_LIMIT:,} documents and this view lists more. "
                "Narrow the filters, then export again.",
            )
            return redirect(back + (f"?{query}" if query else ""))
        content = _master_csv(rows, today)
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="documents-master-list-{stamp:%Y%m%d-%H%M%S}.csv"'
    )
    return response


# ------------------------------------------------------------------------------ the page


def _history(document):
    """The document's audit events, oldest first, as history items: what happened, who, when,
    the reason given and the version it concerned (by label)."""
    events = list(
        AuditEvent.objects.filter(object_type="documents.document", object_id=str(document.pk))
        .select_related("actor")
        .order_by("occurred_at")
    )
    labels, answers = {}, {}
    for pk, label, answer in Version.objects.filter(document=document).values_list(
        "pk", "label", "needs_reading"
    ):
        labels[pk], answers[pk] = label, answer
    items = []
    for event in events:
        after, before = event.after or {}, event.before or {}
        version = after.get("version") or before.get("version")
        detail = f"Version {labels[version]}" if version in labels else ""
        changes = []
        if event.action == "document.edited":
            if before.get("laboratory") != after.get("laboratory"):
                changes.append(
                    (
                        "Performing laboratory",
                        before.get("laboratory_name", ""),
                        after.get("laboratory_name", ""),
                    )
                )
            if before.get("title") != after.get("title"):
                changes.append(("Title", before.get("title", ""), after.get("title", "")))
            if before.get("owner_team") != after.get("owner_team"):
                # The names the event recorded: a team renamed later does not change them.
                changes.append(
                    (
                        "Owner team",
                        before.get("owner_team_name", ""),
                        after.get("owner_team_name", ""),
                    )
                )
        if event.action == "document.review_period_set":
            changes.append(
                (
                    "Review period",
                    period_label(before.get("review_months")),
                    period_label(after.get("review_months")),
                )
            )
        if event.action == "document.version_added":
            # As the event recorded it, or, for an event written without it (by the previous
            # release, still serving during an upgrade), the version's recorded answer, which is
            # set when the version is inserted and never changes; none for a version uploaded
            # before the question was asked.
            answer = after.get("needs_reading", answers.get(version))
            if isinstance(answer, bool):
                detail += f"{', ' if detail else ''}{READING_LABELS[answer].lower()}"
        if event.action == "document.reviewed" and after.get("outcome") in OUTCOME_LABELS:
            detail += f"{', ' if detail else ''}{OUTCOME_LABELS[after['outcome']].lower()}"
        if event.action in ("document.reading_assigned", "document.reading_unassigned"):
            # The name the event recorded: a team or a person renamed later does not change it.
            recorded = after if event.action == "document.reading_assigned" else before
            named = recorded.get("name")
            if named:
                kind = " (team)" if recorded.get("team") else ""
                kind = " (role)" if recorded.get("role") else kind
                detail = f"{named}{kind}"
        if event.action == "document.reading_asked":
            people = after.get("people") or []
            count = len(people) if isinstance(people, list) else 0
            detail += f"{', ' if detail else ''}{count} {'person' if count == 1 else 'people'}"
            if after.get("asked_on"):
                detail += f", from {after['asked_on']}"
        if event.action == "document.version_scheduled" and after.get("effective_from"):
            detail += f", effective from {after['effective_from']}"
        if event.action == "document.retired" and after.get("retired_on"):
            detail = f"Retired from {after['retired_on']}"
        items.append(
            {
                "title": HISTORY_TITLES.get(event.action, event.action),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "detail": detail,
                "changes": changes,
            }
        )
    return items


@never_cache
@login_required
def document_detail(request, pk):
    with one_reading(), services.one_day():
        user = reading_account(request)
        document = _document_or_404(user, pk)
        today = services.laboratory_today()
        _, capabilities = roles_and_capabilities(user)
        types = services.approvable_types(user, capabilities)
        manages = services.may_manage(user)
        every = manages or document.doc_type in types
        versions = [
            _version_status(version, today)
            for version in scanning.with_scan_state(Version.objects.filter(document=document))
            .select_related(
                "document",
                "created_by",
                "submitted_by",
                "withdrawn_by",
                "scheduled_by",
                "approval",
                "rejection",
            )
            .order_by("-pk")
        ]
        current = next((v for v in versions if v.status_code == "effective"), None)
        on_way = next(
            (
                v
                for v in versions
                if v.status_code in ("draft", "in_review", "approved", "scheduled")
            ),
            None,
        )
        sign_offs = {}
        for version in versions:
            version.sign_off = None
            if version.approval_id or version.rejection_id:
                sign_off = version.approval or version.rejection
                sign_off.is_intact = services.decision_intact(version, sign_off)
                sign_off.signed_document = _signed_document(sign_off, document)
                sign_offs[version.pk] = version.sign_off = sign_off
        retired = document.is_retired(today)
        _reviewed(document, today)
        reviews = _reviews(document, current, every)
        last_review = next(
            (review for review in reviews if current and review.version_id == current.pk), None
        )
        if every and on_way is not None:
            on_way.can_submit = manages and on_way.state == VersionState.DRAFT
            on_way.can_approve = (
                on_way.state == VersionState.IN_REVIEW and document.doc_type in types
            )
            if on_way.can_approve:
                on_way.decision_refusal = services.independent_refusal(
                    user, document, on_way, "document_approval"
                )
                on_way.can_return = not on_way.decision_refusal
                on_way.can_approve = on_way.can_return and scanning.state(on_way).available
            on_way.can_withdraw = services.withdrawable(user, document, on_way)
            on_way.can_schedule = (
                manages
                and on_way.state == VersionState.APPROVED
                and on_way.effective_from is None
                and scanning.state(on_way).available
                and document.retired_on is None
            )
        context = {
            "page_title": f"{document.number} {document.title}",
            "document": document,
            "today": today,
            "retired": retired,
            "retiring": document.retired_on is not None and not retired,
            "current": current,
            "current_scan": scanning.state(current) if current else None,
            "current_sign_off": sign_offs.get(current.pk) if current else None,
            "on_way": on_way if every else None,
            "on_way_sign_off": sign_offs.get(on_way.pk) if on_way and every else None,
            "versions": versions if every else [],
            "reads_every": every,
            "can_manage": manages,
            "can_add_version": manages and document.retired_on is None and on_way is None,
            "can_retire": manages and document.retired_on is None and on_way is None,
            "approver_capability": _capability_label(document.doc_type),
            "director": _director(document),
            "history": _history(document) if every else [],
            "reviews": reviews,
            "last_review": last_review,
            "can_set_period": manages and document.retired_on is None,
            "can_review": current is not None
            and scanning.state(current).available
            and document.retired_on is None
            and document.doc_type in types
            and not services.independent_refusal(user, document, current, "document_review"),
        }
        from .reading_views import page_context

        context.update(page_context(user, document, current, versions, every, manages))
        response = render(request, "documents/document_detail.html", context)
    return response


def _reviews(document, current, every):
    """The document's reviews, newest first, each with its sign-off (is_intact) and outcome_label:
    every review for those who read every version, otherwise those of the version in effect."""
    reviews = Review.objects.filter(document=document).select_related(
        "version__document", "sign_off"
    )
    if not every:
        reviews = reviews.filter(version=current.pk if current else None)
    found = list(reviews.order_by("-pk"))  # the latest signed first (selectors.with_review)
    for review in found:
        review.sign_off.is_intact = services.review_intact(review)
        review.outcome_label = OUTCOME_LABELS.get(review.outcome, review.outcome)
    return found


def _signed_document(sign_off, document):
    """The document's number and title as the signer signed them, when either differs from the
    document as it stands now ("" when they are the same)."""
    try:
        signed = signoffs.signed(sign_off)["record"]["document"]
        number, title = str(signed.get("number", "")), str(signed.get("title", ""))
    except AttributeError, KeyError, TypeError, ValueError:
        return ""
    if number == document.number and title == document.title:
        return ""
    return f"{number} {title}".strip()


def _capability_label(doc_type):
    from accounts.roles import CAPABILITIES

    return CAPABILITIES[services.capability_for(doc_type)]


# ------------------------------------------------------------------------------ forms


def _manager_or_403(user):
    if not services.may_manage(user):
        raise PermissionDenied(services.MANAGE_REFUSAL)


def _apply(request, form, apply, success, back):
    """Run `apply` with the form's data; on success redirect to `back` with `success` (a message,
    or a callable that makes one from what `apply` returned). A refusal is added to the form; a
    service refusing the reader as staff answers 403, the module switched off 404."""
    try:
        result = apply(form.cleaned_data)
    except ValidationError as exc:
        _errors(form, exc)
        return None
    except ModuleOff:
        raise
    except PermissionDenied as exc:
        if not _still_staff(request.user):
            raise
        form.add_error(None, str(exc))
        return None
    message = success(result) if callable(success) else success
    if message:
        messages.success(request, message)
    else:
        messages.info(request, "No changes to save.")
    return redirect(back)


@login_required
@_form_reading
def document_create(request):
    user = request.user
    selectors.staff_documents(user)  # 404 while the module is off
    _manager_or_403(user)
    form = DocumentForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            document = services.create_document(
                actor=user,
                number=form.cleaned_data["number"],
                title=form.cleaned_data["title"],
                doc_type=form.cleaned_data["doc_type"],
                owner_team=form.cleaned_data["owner_team"],
                laboratory=form.cleaned_data["laboratory"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied as exc:
            if not _still_staff(user):
                raise
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Document added. Upload its first version next.")
            return redirect(_document_url(document))
    title = "New document"
    return _render(
        request,
        "documents/document_form.html",
        {
            "page_title": title,
            "form": form,
            "submit_label": "Create document",
            "cancel_url": reverse("documents:list"),
            "crumbs": [(LIST_TITLE, None), (LIST_TAB, reverse("documents:list")), (title, None)],
        },
    )


def _document_form(
    request,
    pk,
    *,
    form_class,
    title,
    submit_label,
    initial,
    apply,
    success,
    available,
    template="documents/document_form.html",
    extra=None,
    destructive=False,
    form_kwargs=None,
    carry=None,
    say_unavailable=False,
):
    """One form of a document's page. `available(document)` is "" when the change can be made on
    this reading, otherwise why not: the form is then not offered (a GET returns to the document
    with the reason; a POST is still decided by the service, which says the same)."""
    user = request.user
    document = _document_or_404(user, pk)
    form_kwargs = (form_kwargs(document) if callable(form_kwargs) else form_kwargs) or {}
    sent = request.POST if request.method == "POST" else None
    form = form_class(
        sent,
        request.FILES if sent is not None else None,
        initial={"expected_revision": document.revision, **(initial(document) or {})},
        **form_kwargs,
    )
    reason = available(document)
    if not services.may_manage(user):
        # A form drawn from an earlier reading, when the reader may still have managed
        # documents, is shown again with the stale message and the input kept.
        if not _posted_earlier(request, document.revision):
            raise PermissionDenied(services.MANAGE_REFUSAL)
        form.is_valid()
        form.add_error(None, services.STALE)
    elif reason and request.method != "POST":
        messages.info(request, reason)
        return redirect(_document_url(document))
    elif request.method == "POST" and form.is_valid():
        done = _apply(
            request, form, lambda data: apply(document, data), success, _document_url(document)
        )
        if done is not None:
            return done
    elif _posted_earlier(request, document.revision):
        form.add_error(None, services.STALE)

    def draw(document, unavailable=""):
        return _render(
            request,
            template,
            {
                "page_title": title,
                "form": form,
                "document": document,
                "submit_label": submit_label,
                "destructive": destructive,
                "cancel_url": _document_url(document),
                "crumbs": _crumbs(document, title),
                "unavailable": unavailable,
                **((extra(document) if callable(extra) else extra) or {}),
            },
        )

    if request.method != "POST":
        return draw(document)
    # Drawn again as the document now stands, with what the page shows of it and the form's
    # choices, from one reading, posting its revision. With `say_unavailable`, a change the
    # document no longer allows, or the reader may no longer make, says why, whatever else was
    # refused, and offers no submit.
    with one_reading(), services.one_day():
        user = reading_account(request)
        document = _document_or_404(user, pk)
        _carry_revision(form, document.revision)
        if carry is not None:
            carry(form, document)
        unavailable = ""
        if say_unavailable:
            unavailable = available(document) or (
                "" if services.may_manage(user) else services.MANAGE_REFUSAL
            )
        if unavailable:
            _says_unavailable(form, unavailable)
        return draw(document, unavailable)


@login_required
@_form_reading
def document_edit(request, pk):
    return _document_form(
        request,
        pk,
        form_class=DocumentForm,
        form_kwargs=lambda d: {"document": d},
        carry=DocumentForm.configure_laboratory,
        title="Edit details",
        submit_label="Save details",
        initial=lambda d: {"title": d.title, "owner_team": d.owner_team_id},
        apply=lambda d, data: services.edit_document(
            actor=request.user,
            document=d,
            title=data["title"],
            owner_team=data["owner_team"],
            laboratory=data["laboratory"] if "laboratory" in request.POST else quality.UNCHANGED,
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        ),
        success=lambda result: "Details saved." if result[1] else "",
        available=lambda d: "",
    )


def _no_new_version(document):
    today = services.laboratory_today()
    if document.retired_on is not None:
        return services.RETIRED
    on_way = services.open_version(document, today)
    if on_way is not None:
        return services.waiting_message(on_way)
    return ""


@login_required
@_form_reading
def version_add(request, pk):
    return _document_form(
        request,
        pk,
        form_class=VersionForm,
        title="Upload a version",
        submit_label="Upload version",
        initial=lambda d: {"label": _next_label(d)},
        apply=lambda d, data: services.add_version(
            actor=request.user,
            document=d,
            label=data["label"],
            change_summary=data["change_summary"],
            upload=data["upload"],
            expected_revision=data["expected_revision"],
            needs_reading=data["needs_reading"],
        ),
        success="Version uploaded as a draft. Send it for approval when it is ready.",
        available=_no_new_version,
        template="documents/version_form.html",
        extra=lambda d: {"current": _current(d)},
        carry=_carry_reading,
    )


def _carry_reading(form, document):
    """Drawn again, the upload form shows the reading answer it records: one sent without the
    question (a form drawn before it was asked) records yes, so Yes is chosen."""
    if not form.data.get("needs_reading"):
        form.data["needs_reading"] = READING_YES


def _next_label(document):
    """A first suggestion for the version label: one more than the number of versions that
    were not withdrawn."""
    count = Version.objects.filter(document=document).exclude(state=VersionState.WITHDRAWN).count()
    return str(count + 1)


def _current(document):
    today = services.laboratory_today()
    found = selectors.in_effect(today).filter(document=document).first()
    return _version_status(found, today) if found else None


@login_required
@_form_reading
def document_retire(request, pk):
    def available(document):
        if document.retired_on is not None:
            return "This document is already retired."
        on_way = services.open_version(document)
        if on_way is not None:
            if on_way.effective_from is not None:
                return services.waiting_message(on_way)
            return (
                "This document has a version on its way. Withdraw it, or let it take effect, "
                "before retiring the document."
            )
        return ""

    return _document_form(
        request,
        pk,
        form_class=RetireForm,
        title="Retire document",
        submit_label="Retire document",
        initial=lambda d: {"retired_on": services.laboratory_today()},
        apply=lambda d, data: services.retire_document(
            actor=request.user,
            document=d,
            retired_on=data["retired_on"],
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        ),
        success="Document retired from the day you chose.",
        available=available,
        destructive=True,
        extra=lambda d: {"current": _current(d)},
    )


@login_required
@_form_reading
def review_period(request, pk):
    def available(document):
        return services.PERIOD_RETIRED if document.retired_on is not None else ""

    def extra(document):
        today = services.laboratory_today()
        _reviewed(document, today)
        return {"current": _current(document)}

    def shown_version(document):
        current = services.in_effect_version(document, services.laboratory_today())
        return current.pk if current else 0

    def carry(form, document):
        # Drawn again, it posts the version in effect it now shows; when that is not the one it
        # was sent with, another version took effect since it was drawn, so it says so (whatever
        # else was refused).
        now = str(shown_version(document))
        posted = str(form.data.get("shown_version", "") or "")
        if posted and posted != now and services.STALE not in form.non_field_errors():
            form.add_error(None, services.STALE)
        form.data["shown_version"] = now

    return _document_form(
        request,
        pk,
        form_class=ReviewPeriodForm,
        title="Set review period",
        submit_label="Save review period",
        initial=lambda d: {"review_months": d.review_months, "shown_version": shown_version(d)},
        apply=lambda d, data: services.set_review_period(
            actor=request.user,
            document=d,
            review_months=data["review_months"],
            reason=data["reason"],
            expected_revision=data["expected_revision"],
            # None (sent without it, not drawn by this page): not checked.
            shown_version=data.get("shown_version"),
        ),
        success=lambda result: "Review period saved." if result[1] else "",
        available=available,
        template="documents/review_period_form.html",
        extra=extra,
        carry=carry,
        say_unavailable=True,
    )


# ------------------------------------------------------------------------------ a version


def _version_or_404(user, document, version_pk, today):
    """A version of `document` that `user` reads (every version for managers and approvers of
    its type; none of the others reach a version's form): 404 otherwise."""
    version = (
        Version.objects.select_related("created_by", "submitted_by", "approval")
        .filter(document=document, pk=version_pk)
        .first()
    )
    if version is None or not selectors.reads_every_version(user, document):
        raise Http404(services.NOT_FOUND)
    return _version_status(version, today)


def _version_form(
    request,
    pk,
    version_pk,
    *,
    form_class,
    title,
    submit_label,
    allowed,
    available,
    apply,
    success,
    template="documents/version_action.html",
    destructive=False,
    initial=None,
    form_kwargs=None,
    extra=None,
    digest=None,
):
    """One form about one version. `allowed(user, document, version)` is whether the reader may
    ever make this change (403 otherwise); `available(document, version)` is why the version's
    state makes it impossible now ("" when it does not)."""
    user = request.user
    try:
        document = _document_or_404(user, pk)
        today = services.laboratory_today()
        version = _version_or_404(user, document, version_pk, today)
    except PermissionDenied, Http404:
        if request.method == "POST" and digest:
            signing.refused(request, form_class.signing_kind)
        raise

    def blocked(user, document, version):
        reason = available(document, version)
        if not reason and digest:
            reason = services.independent_refusal(user, document, version, form_class.signing_kind)
        return reason

    sent = request.POST if request.method == "POST" else None
    form = form_class(
        sent,
        initial={"expected_revision": document.revision, **(initial or {})},
        **(form_kwargs or {}),
    )
    if not allowed(user, document, version):
        # A form drawn from an earlier reading, when the reader may have been allowed, is shown
        # again with the stale message and the input kept; otherwise the change is not theirs.
        if request.method == "POST" and digest:
            form.refused()
        if not _posted_earlier(request, document.revision):
            raise PermissionDenied("You cannot make this change to this version.")
        form.is_valid()
        form.add_error(None, services.STALE)
    else:
        if digest is not None:
            form.bind_history("document", document.pk)
        reason = blocked(user, document, version)
        if reason and request.method != "POST":
            messages.info(request, reason)
            return redirect(_document_url(document))
        check = getattr(form, "check_signing", None)
        earlier = _posted_earlier(request, document.revision)
        posted = str(request.POST.get("shown_digest", "") or "")
        shown_changed = (
            digest is not None
            and request.method == "POST"
            and posted != digest(document, version, _account_now(user))
        )
        if check and request.method == "POST" and (reason or earlier or shown_changed):
            # A signing drawn from an earlier reading, of a version whose state no longer allows
            # it, or showing something else (the signer's name included) than it would now, is
            # refused before its password is checked; a change saved after this decision is
            # refused by the service, after the password is checked.
            form.refused()
            form.is_valid()
            form.add_error(None, services.STALE if earlier else (reason or services.SHOWN_CHANGED))
        elif request.method == "POST" and (check() if check else form.is_valid()):
            done = _apply(
                request,
                form,
                lambda data: apply(document, version, data, form),
                success,
                _document_url(document),
            )
            if done is not None:
                return done
        elif _posted_earlier(request, document.revision):
            form.add_error(None, services.STALE)

    def draw(document, version, user, unavailable=""):
        if digest is not None:
            _carry_digest(form, digest(document, version, user), unavailable)
        return _render(
            request,
            template,
            {
                "page_title": title,
                "form": form,
                "document": document,
                "version": version,
                "submit_label": submit_label,
                "destructive": destructive,
                "cancel_url": _document_url(document),
                "crumbs": _crumbs(document, title),
                "signer": user,
                "director": _director(document),
                "unavailable": unavailable,
                **((extra(document, version) if extra else None) or {}),
            },
        )

    if request.method != "POST":
        return draw(document, version, user)
    # Drawn again as the document, the version and the signer now stand, on today's date, from
    # one reading, posting its revision; a version whose state no longer allows the step says so
    # and offers no submit.
    with one_reading(), services.one_day():
        user = reading_account(request)
        document = _document_or_404(user, pk)
        version = _version_or_404(user, document, version_pk, services.laboratory_today())
        _carry_revision(form, document.revision)
        unavailable = blocked(user, document, version) or (
            "" if allowed(user, document, version) else NOT_YOURS
        )
        if unavailable and unavailable not in form.non_field_errors():
            form.add_error(None, unavailable)
        if unavailable:
            # The sign-off section is not drawn when signing is unavailable: no error may point
            # at its password field.
            for field in (
                confirmation.USERNAME_FIELD,
                confirmation.PASSWORD_FIELD,
                confirmation.CODE_FIELD,
                "history_boundary",
            ):
                form.errors.pop(field, None)
        elif digest is not None:
            form.redraw_history("document", document.pk)
        return draw(document, version, user, unavailable)


def _is_manager(user, document, version):
    return services.may_manage(user)


@login_required
@_form_reading
def version_submit(request, pk, version_pk):
    return _version_form(
        request,
        pk,
        version_pk,
        form_class=RevisionForm,
        title="Send for approval",
        submit_label="Send for approval",
        allowed=_is_manager,
        available=lambda d, v: (
            "" if v.state == VersionState.DRAFT else "Only a draft is sent for approval."
        ),
        apply=lambda d, v, data, form: services.submit_version(
            actor=request.user,
            document=d,
            version_id=v.pk,
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        ),
        success="Version sent for approval.",
    )


@login_required
@_form_reading(signing_form=True)
def version_approve(request, pk, version_pk):
    return _decision_form(request, pk, version_pk, returning=False)


@login_required
@_form_reading(signing_form=True)
def version_return(request, pk, version_pk):
    return _decision_form(request, pk, version_pk, returning=True)


def _decision_form(request, pk, version_pk, *, returning):
    def apply(document, version, data, form):
        service = services.return_version if returning else services.approve_version
        return service(
            actor=request.user,
            document=document,
            version_id=version.pk,
            expected_revision=data["expected_revision"],
            proof=form.proof,
            request_ref=getattr(request, "request_id", "") or "",
            shown_digest=data["shown_digest"],
            reason=data["reason"],
        )

    def available(document, version):
        if version.state == VersionState.IN_REVIEW:
            return "" if returning else services.file_refusal(version)
        return (
            "Only a version in review is returned."
            if returning
            else "Only a version in review is approved."
        )

    return _version_form(
        request,
        pk,
        version_pk,
        form_class=ReturnForm if returning else ApproveForm,
        form_kwargs={"request": request},
        title="Return version" if returning else "Approve version",
        submit_label="Sign return" if returning else "Sign approval",
        allowed=lambda user, d, v: services.may_approve(user, d.doc_type),
        available=available,
        apply=apply,
        success="Version returned. Upload a revised version when ready."
        if returning
        else "Version approved. Set the day it takes effect next.",
        template="documents/version_approve.html",
        digest=lambda d, v, user: services.digest_shown(services.signed_facts(d, v), user),
        extra=lambda d, v: {"returning": returning},
        destructive=returning,
    )


@login_required
@_form_reading
def version_withdraw(request, pk, version_pk):
    def available(document, version):
        if version.state == VersionState.WITHDRAWN:
            return "This version is already withdrawn."
        if version.state == VersionState.APPROVED and version.effective_from is not None:
            return "A version with an effective date is not withdrawn."
        return ""

    return _version_form(
        request,
        pk,
        version_pk,
        form_class=WithdrawForm,
        title="Withdraw version",
        submit_label="Withdraw version",
        allowed=_is_manager,
        available=available,
        apply=lambda d, v, data, form: services.withdraw_version(
            actor=request.user,
            document=d,
            version_id=v.pk,
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        ),
        success="Version withdrawn. It stays on record.",
        destructive=True,
    )


@login_required
@_form_reading
def version_schedule(request, pk, version_pk):
    def available(document, version):
        if document.retired_on is not None:
            return services.RETIRED
        if version.state != VersionState.APPROVED or version.effective_from is not None:
            return "Only an approved version without an effective date takes one."
        return services.file_refusal(version)

    return _version_form(
        request,
        pk,
        version_pk,
        form_class=ScheduleForm,
        title="Set effective date",
        submit_label="Set effective date",
        allowed=_is_manager,
        available=available,
        initial={"effective_from": services.laboratory_today()},
        apply=lambda d, v, data, form: services.schedule_version(
            actor=request.user,
            document=d,
            version_id=v.pk,
            effective_from=data["effective_from"],
            reason=data["reason"],
            expected_revision=data["expected_revision"],
        ),
        success="Effective date set.",
        extra=lambda d, v: (
            {"signed_document": _signed_document(v.approval, d)}
            if d.doc_type == DocumentType.CLIENT_INSTRUCTION and v.approval_id
            else {}
        ),
    )


@login_required
@_form_reading(signing_form=True)
def version_review(request, pk, version_pk):
    def extra(document, version):
        today = services.laboratory_today()
        _reviewed(document, today)
        reviews = Review.objects.filter(version=version).select_related("sign_off")
        last = reviews.order_by("-pk").first()
        if last is not None:
            last.outcome_label = OUTCOME_LABELS.get(last.outcome, last.outcome)
        return {
            "last_review": last,
            "next_if_clear": (
                services.add_months(today, document.review_months)
                if document.review_months
                else None
            ),
        }

    return _version_form(
        request,
        pk,
        version_pk,
        form_class=ReviewForm,
        form_kwargs={"request": request},
        title="Review version",
        submit_label="Sign review",
        allowed=lambda user, d, v: services.may_approve(user, d.doc_type),
        available=lambda d, v: services.review_refusal(d, v, services.laboratory_today()),
        apply=lambda d, v, data, form: services.review_version(
            actor=request.user,
            document=d,
            version_id=v.pk,
            outcome=data["outcome"],
            note=data["note"],
            reason=data["reason"],
            expected_revision=data["expected_revision"],
            proof=form.proof,
            request_ref=getattr(request, "request_id", "") or "",
            shown_digest=data["shown_digest"],
        ),
        success=lambda review: (
            "Review signed: no change needed."
            if review.outcome == ReviewOutcome.NO_CHANGE
            else "Review signed: revision needed. A supervisor uploads the revised version as a "
            "draft."
        ),
        template="documents/version_review.html",
        extra=extra,
        digest=lambda d, v, user: services.digest_shown(services.review_shown(d, v), user),
    )


# ------------------------------------------------------------------------------ the file


@never_cache
@login_required
@require_GET
def version_file(request, pk, version_pk):
    """Download a version's file: served as an attachment with a generated name, the type
    decided at upload, no sniffing, no caching and a sandboxing content policy."""
    with one_reading(), services.one_day():
        account = reading_account(request)
        try:
            version = selectors.readable_version(account, version_pk)
        except Version.DoesNotExist as error:
            raise Http404(services.NOT_FOUND) from error
        if version.document_id != pk:
            raise Http404(services.NOT_FOUND)
        data = selectors.file_bytes(version)
    return file_response(
        data, content_type=version.content_type, size=version.size, filename=version.download_name
    )
