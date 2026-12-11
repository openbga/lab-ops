"""Staff pages of possible recurrences in the nonconformance module: the Recurrences list (a
Quality tab) and the form that records whether one is a recurrence. A CAPA's and a
nonconformance's pages show their watches and marks (capa_views, views).

As on the trend pages (trend_views), every view starts from nonconformance.recurrence's reads
(staff only; 404 while the module is off) and the decision goes through its service, which checks
the role, the mark's state and its revision again under lock. The form is drawn from one reading
and posts the mark's revision; a refused save shows the service's message with the input kept.
What a person types is kept across a session limit under a key naming the form and the mark
("recurrence-12-decision"). Every staff role reads them; the CAPA's owner or a supervisor records
the decision.
"""

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.urls import reverse

from core.lists import list_response

from . import recurrence
from .models import PLAN_EDITABLE_STATUSES, CapaStatus
from .recurrence_forms import (
    SHOW_DECIDED,
    SHOW_MINE,
    SHOW_WAITING,
    RecurrenceDecisionForm,
    RecurrenceFilter,
)
from .views import _drawn_in_reading, _form_response

LIST_TITLE = "Recurrences"
TEMPLATE = "nonconformance/recurrence_form.html"


def _key(*parts):
    """The key what a session limit keeps of a form is kept under (accounts.kept): the form and
    the mark it belongs to, by id. No record content."""
    return "-".join(["recurrence", *(str(part) for part in parts)])


def _list_url():
    return reverse("nonconformance:recurrence-list")


def _capa_url(capa):
    """The CAPA's page: where a decision returns to. Never with a fragment: the form dialog
    reloads the page it was opened from only when the address it is sent to differs by more than
    its fragment (core.form_dialog)."""
    return reverse("nonconformance:capa-detail", args=[capa.pk])


def _capa_section(capa):
    """The CAPA page's Recurrence watch panel, for the form's Cancel link on a page of its own."""
    return _capa_url(capa) + "#recurrence-heading"


def _mark_or_404(user, pk):
    row = (
        recurrence.staff_marks(user)
        .select_related("nonconformance", "watch__capa__owner", "decided_by", "marked_by")
        .filter(pk=pk)
        .first()
    )
    if row is None:
        raise Http404("No such possible recurrence.")
    return row


# ------------------------------------------------------------------------------ the list

COLUMNS = {
    "nonconformance": "nonconformance__number",
    "capa": "watch__capa__number",
    "marked_at": "marked_at",
    "decision": "decision",
}


def _refine(user):
    def refine(queryset, cleaned):
        show = cleaned.get("show") or SHOW_WAITING
        if show == SHOW_WAITING:
            return recurrence.waiting(queryset)
        if show == SHOW_MINE:
            return recurrence.waiting(queryset).filter(watch__capa__owner=user)
        if show == SHOW_DECIDED:
            return queryset.exclude(decision="")
        return queryset

    return refine


def recurrence_list_query(user):
    rows = recurrence.staff_marks(user).select_related("nonconformance", "watch__capa")
    return {
        "queryset": rows,
        "form_class": RecurrenceFilter,
        "search_fields": ("nonconformance__number", "watch__capa__number", "area"),
        "filter_fields": {"decision": "decision"},
        "refine": _refine(user),
    }


@login_required
def recurrence_list(request):
    user = request.user
    return list_response(
        request,
        **recurrence_list_query(user),
        columns=COLUMNS,
        default_sort="-marked_at",
        template="nonconformance/recurrence_list.html",
        title=LIST_TITLE,
        inline=("show",),
        more=("decision",),
        placeholder="Nonconformance, CAPA or area",
        extra={
            "has_any": recurrence.staff_marks(user).exists(),
            "watch_days": recurrence.watch_days(),
        },
    )


# ------------------------------------------------------------------------------ the decision


def _next_steps(capa, nc):
    """What the decision form says can follow a recurrence, for both records as this reading
    shows them: only what their states allow (capa_services.plan_refusal, can_open_from)."""
    if capa.is_closed:
        then = f"a supervisor can reopen {capa.number} to change its plan"
    elif capa.status in PLAN_EDITABLE_STATUSES:
        then = f"{capa.number} is open again: its owner or a supervisor can change its plan"
    elif capa.status == CapaStatus.PLAN_APPROVAL:
        then = (
            f"{capa.number} is open again, its plan waiting for approval: returned for changes, "
            "its plan can change"
        )
    else:
        then = (
            f"{capa.number} is open again, in {capa.get_status_display()}: its plan changes once "
            "it is back in Implementing"
        )
    start = "" if nc.is_closed else f", or a CAPA can be started from {nc.number}"
    return f"The decision is recorded once, on both records. If it is a recurrence, {then}{start}."


@login_required
@_drawn_in_reading
def recurrence_decision(request, pk):
    """Record whether a possible recurrence is one (the CAPA's owner or a supervisor)."""
    user = request.user
    row = _mark_or_404(user, pk)
    capa = row.watch.capa
    # Bound on every POST, an empty one included, so its required fields are named; one sent
    # without a revision is given this reading's, so the form drawn again can be saved.
    posted = request.POST if request.method == "POST" else None
    if posted is not None and not (posted.get("expected_revision") or "").strip():
        posted = posted.copy()
        posted["expected_revision"] = str(row.revision)
    form = RecurrenceDecisionForm(posted, initial={"expected_revision": row.revision})
    if posted is not None and not row.is_waiting and not form.is_valid():
        # Decided meanwhile: completing the fields cannot make it saveable, so it says so.
        form.add_error(None, recurrence.DECIDED)
    title = "Record whether it is a recurrence"

    def drawn():
        return {
            "mark": row,
            "nc": row.nonconformance,
            "capa": capa,
            "watch": row.watch,
            "cancel_url": _capa_section(capa),
            "crumbs": [
                (LIST_TITLE, _list_url()),
                (
                    row.nonconformance.number,
                    reverse("nonconformance:detail", args=[row.nonconformance_id]),
                ),
                (title, None),
            ],
        }

    def apply(data):
        recurrence.decide(actor=user, mark=row, **data)

    return _form_response(
        request,
        row,
        form,
        title=title,
        submit_label="Record decision",
        apply=apply,
        success="Decision recorded.",
        notes=(_next_steps(capa, row.nonconformance),),
        template=TEMPLATE,
        extra=drawn,
        unavailable="" if row.is_waiting else recurrence.DECIDED,
        allowed=recurrence.can_decide(user, capa),
        refusal=recurrence.DECIDER,
        keep=_key(row.pk, "decision"),
        url=_capa_url(capa),
        stale=recurrence.STALE,
    )
