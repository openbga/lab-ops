"""Staff pages of the audit programme: the list of programmes, a programme's page with what it
covers, its forms, its approval and each approved revision.

As on the audit pages (internal_audits.views), every view starts from internal_audits.selectors
(staff only; 404 while the module is off) and every change goes through
internal_audits.programme_services, which checks the role, the programme's state and its revision
again under lock. A page and its forms are drawn from one reading (core.concurrency.one_reading):
each form posts the revision of the programme the page showed, and a refused save shows the
service's message with the input kept. What a person types is kept across a session limit
(accounts.kept) under a key naming the form and the programme ("aup-3-item-7-edit"); a signature's
password never is. Messages are fixed text and saving redirects to the programme's address only.
"""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from core import signoffs
from core.lists import list_response
from core.models import AuditEvent, SignOff, SignOffMeaning
from nonconformance import signing
from nonconformance.views import (
    Closing,
    _closing_response,
    _drawn_in_reading,
    _errors,
    _form_response,
    _still_staff,
)

from . import coverage, programme_services, selectors, services
from .forms import ReasonForm, SignForm
from .models import Factor, ProgrammeApproval, ProgrammeItem, ProgrammeStatus
from .programme_forms import (
    SHOW_ALL,
    ItemForm,
    ProgrammeCreateForm,
    ProgrammeEditForm,
    ProgrammeFilter,
)
from .views import LIST_TITLE

PROGRAMMES_TITLE = "Audit programmes"
# What approving a programme signs (programme_services.approval_facts), each value of its kind.
REVISION_SHAPE = {
    "programme": {
        "id": signing.NUMBER,
        "number": signing.NONBLANK,
        "title": signing.NONBLANK,
        "period_from": signing.DAY,
        "period_to": signing.DAY,
        "approach": signing.NONBLANK,
    },
    "revision": signing.NUMBER,
    "items": [
        {
            "id": signing.NUMBER,
            "number": signing.NUMBER,
            "area": signing.NONBLANK,
            "processes": signing.TEXT,
            "requirements": signing.TEXT,
            "audits_due": signing.NUMBER,
            "factors": [signing.NONBLANK],
            "reason": signing.NONBLANK,
            "first_approved_in": signing.NUMBER,
        }
    ],
    "removed": [
        {
            "id": signing.NUMBER,
            "number": signing.NUMBER,
            "area": signing.NONBLANK,
            "reason": signing.NONBLANK,
            "removed_at": signing.MOMENT,
        }
    ],
}
TEMPLATE = "internal_audits/programme_action_form.html"
STATUS_LABELS = dict(ProgrammeStatus.choices)
FACTOR_LABELS = dict(Factor.choices)


def _programme_or_404(user, pk):
    """The programme, read once for the page and its form (404 while the module is off)."""
    programme = selectors.staff_programmes(user).select_related("created_by").filter(pk=pk).first()
    if programme is None:
        raise Http404("No such programme.")
    return programme


def _url(programme, anchor=""):
    url = reverse("internal_audits:programme-detail", args=[programme.pk])
    return f"{url}#{anchor}" if anchor else url


def _list_crumbs():
    return [
        (LIST_TITLE, reverse("internal_audits:list")),
        (PROGRAMMES_TITLE, reverse("internal_audits:programme-list")),
    ]


def _crumbs(programme, title):
    return [*_list_crumbs(), (programme.number, _url(programme)), (title, None)]


def _key(*parts):
    """The key what a session limit keeps of a form is kept under (accounts.kept): the form and
    the records it belongs to, by id. No record content."""
    return "-".join(["aup", *(str(part) for part in parts)])


def _revision(programme):
    return {"expected_revision": programme.revision}


def _form(request, programme, form, *, title, extra=None, anchor="", **kwargs):
    """One form of the programme page (nonconformance.views._form_response, with the programme's
    address, stale message, breadcrumbs and template)."""

    def base():
        return {
            "programme": programme,
            "cancel_url": _url(programme, anchor),
            "crumbs": _crumbs(programme, title),
        }

    def drawn():
        values = extra() if callable(extra) else (extra or {})
        return {**base(), **values}

    kwargs.setdefault("template", TEMPLATE)
    kwargs.setdefault("stale", programme_services.STALE)
    # Saving returns to the programme's address itself (memory: the form dialog reloads the page
    # it was opened from only when the address differs by more than a fragment).
    return _form_response(
        request,
        programme,
        form,
        title=title,
        url=_url(programme),
        extra=drawn,
        base=base,
        **kwargs,
    )


# ------------------------------------------------------------------------------ the list

PROGRAMME_COLUMNS = {
    "number": "pk",
    "title": "title",
    "period_from": "period_from",
    "status": "status",
    "items": "live_item_count",
}


def _programme_refine(today):
    def refine(queryset, cleaned):
        if (cleaned.get("show") or "") == SHOW_ALL:
            return queryset
        return queryset.filter(period_to__gte=today)

    return refine


@login_required
def programme_list(request):
    user = request.user
    today = services.laboratory_today()
    programmes = selectors.staff_programmes(user).annotate(
        live_item_count=Count("items", filter=Q(items__removed_at__isnull=True), distinct=True)
    )
    return list_response(
        request,
        queryset=programmes,
        columns=PROGRAMME_COLUMNS,
        default_sort="-period_from",
        form_class=ProgrammeFilter,
        search_fields=("number", "title"),
        filter_fields={"status": "status"},
        template="internal_audits/programme_list.html",
        title=PROGRAMMES_TITLE,
        inline=("show", "status"),
        placeholder="Number or title",
        refine=_programme_refine(today),
        extra={
            "can_keep": programme_services.can_keep(user),
            "has_any": selectors.staff_programmes(user).exists(),
            "today": today,
        },
    )


@login_required
@_drawn_in_reading
def programme_create(request):
    user = request.user
    selectors.staff_programmes(user)  # 404 while the module is off; 403 for a non-staff reader
    if not programme_services.can_keep(user):
        raise PermissionDenied(programme_services.KEEPER)
    form = ProgrammeCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            programme = programme_services.create_programme(
                actor=user,
                title=data["title"],
                period_from=data["period_from"],
                period_to=data["period_to"],
                approach=data["approach"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except PermissionDenied:
            if not _still_staff(user):
                raise
            form.add_error(None, programme_services.KEEPER)
        else:
            messages.success(request, "Programme written. Add the areas and processes it covers.")
            return redirect(_url(programme))
    response = render(
        request,
        "internal_audits/programme_form.html",
        {
            "form": form,
            "page_title": "Write an audit programme",
            "submit_label": "Write programme",
            "cancel_url": reverse("internal_audits:programme-list"),
            "crumbs": [*_list_crumbs(), ("Write an audit programme", None)],
        },
    )
    add_never_cache_headers(response)
    return response


# ------------------------------------------------------------------------------ the programme page

ACTION_TITLES = {
    "audit_programme.created": "Programme written",
    "audit_programme.updated": "Details changed",
    "audit_programme.item_added": "Item added",
    "audit_programme.item_updated": "Item changed",
    "audit_programme.item_removed": "Item removed",
    "audit_programme.approved": "Programme approved",
}


def _history(programme):
    """The programme's events, oldest first, as history items: coded values (statuses, item
    numbers, revisions) only, never the stored text."""
    events = (
        AuditEvent.objects.filter(
            object_type=programme_services.SIGNED_RECORD, object_id=str(programme.pk)
        )
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    items = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        changes, detail = [], ""
        if "status" in after and before.get("status") != after["status"]:
            changes.append(
                (
                    "Status",
                    STATUS_LABELS.get(before.get("status"), "—"),
                    STATUS_LABELS.get(after["status"], "—"),
                )
            )
        number = (after or before).get("number")
        if event.action.startswith("audit_programme.item_") and type(number) is int:
            detail = f"Item {number}"
        elif event.action == "audit_programme.approved":
            revision = after.get("approved_revision")
            detail = f"Revision {revision}" if type(revision) is int else ""
        items.append(
            {
                "title": ACTION_TITLES.get(event.action, event.action),
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": detail,
            }
        )
    return items


def _signed(approval, sign_off, programme):
    """What a stored approval signed (the approval_facts record), when its sign-off is what
    approving the programme wrote: intact, meaning Approved, of this programme, whose signed facts
    name this programme and this revision number. None for anything else stored there: it is not
    shown as signed."""
    if sign_off is None or (sign_off.record_type, sign_off.record_id) != (
        programme_services.SIGNED_RECORD,
        programme.pk,
    ):
        return None
    if sign_off.version >= 2 and sign_off.kind != "audit_programme":
        return None
    if sign_off.meaning != SignOffMeaning.APPROVED or not signoffs.intact(sign_off):
        return None
    record = signoffs.signed(sign_off).get("record")
    if not isinstance(record, dict) or not isinstance(record.get("programme"), dict):
        return None
    number, signed_id = record.get("revision"), record["programme"].get("id")
    if type(number) is not int or number != approval.number:
        return None
    if type(signed_id) is not int or signed_id != programme.pk:
        return None
    # Every value an approval writes, each of its kind, with at least one item (an approval needs
    # one): anything less is not shown as what was approved.
    if not signing._shaped(record, REVISION_SHAPE) or not record["items"]:
        return None
    return record


def _approvals(programme):
    """The programme's approved revisions, newest first, each with `sign_off` and `holds` (its
    sign-off is what approving it wrote)."""
    approvals = list(ProgrammeApproval.objects.filter(programme=programme).order_by("-number"))
    sign_offs = SignOff.objects.in_bulk([approval.sign_off_id for approval in approvals])
    for approval in approvals:
        approval.sign_off = sign_offs.get(approval.sign_off_id)
        approval.holds = _signed(approval, approval.sign_off, programme) is not None
    return approvals


@login_required
@_drawn_in_reading
def programme_detail(request, pk):
    user = request.user
    programme = _programme_or_404(user, pk)
    today = services.laboratory_today()
    rows = coverage.programme_coverage(programme, today, selectors.staff_audits(user))
    for row in rows:
        row.factor_names = [FACTOR_LABELS.get(value, value) for value in row.item.factors]
    live = [row for row in rows if row.item.removed_at is None]
    can_keep = programme_services.can_keep(user)
    can_approve = programme_services.can_approve(user)
    approve_refusal = programme_services.approve_refusal(
        programme, live_count=len(live), user=user if can_approve else None
    )
    toc = [
        ("details-heading", "Details"),
        ("coverage-heading", "Coverage"),
        ("revisions-heading", "Approved revisions"),
        ("history-heading", "History"),
    ]
    response = render(
        request,
        "internal_audits/programme_detail.html",
        {
            "programme": programme,
            "rows": rows,
            "live_rows": live,
            "removed_rows": [row for row in rows if row.item.removed_at is not None],
            "overdue": sum(row.overdue for row in live),
            # Each audit once, though it may be planned from more than one item.
            "open_findings": sum(
                audit.open_finding_count
                for audit in {audit.pk: audit for row in live for audit in row.audits}.values()
            ),
            "can_keep": can_keep,
            "can_approve": can_approve,
            "approve_refusal": approve_refusal,
            "approvals": _approvals(programme),
            "today": today,
            "history": _history(programme),
            "toc": toc,
        },
    )
    return response


# ------------------------------------------------------------------------------ forms


@login_required
@_drawn_in_reading
def programme_edit(request, pk):
    user = request.user
    programme = _programme_or_404(user, pk)
    approved = programme.approved_revision > 0
    form = ProgrammeEditForm(
        request.POST or None,
        approved=approved,
        initial={
            **_revision(programme),
            "title": programme.title,
            "period_from": programme.period_from,
            "period_to": programme.period_to,
            "approach": programme.approach,
        },
    )

    def apply(data):
        programme_services.update_programme(
            actor=user,
            programme=programme,
            expected_revision=data["expected_revision"],
            title=data["title"],
            period_from=data["period_from"],
            period_to=data["period_to"],
            approach=data["approach"],
            reason=data.get("reason", ""),
        )

    notes = []
    if approved:
        notes.append(
            "The programme has been approved: give the reason for the change. It is marked "
            "Changed since approval until a supervisor approves it again."
        )
    return _form(
        request,
        programme,
        form,
        title="Edit programme",
        submit_label="Save programme",
        apply=apply,
        success="Programme saved.",
        notes=notes,
        template="internal_audits/programme_form.html",
        allowed=programme_services.can_keep(user),
        refusal=programme_services.KEEPER,
        keep=_key(programme.pk, "edit"),
    )


def _item_values(data):
    return {
        "area": data["area"],
        "processes": data["processes"],
        "requirements": data["requirements"],
        "audits_due": data["audits_due"],
        "factors": list(data["factors"]),
        "reason": data["reason"],
    }


def _changed_note(programme):
    if programme.approved_revision > 0:
        return [
            "The programme has been approved: this change marks it Changed since approval until "
            "a supervisor approves it again."
        ]
    return []


@login_required
@_drawn_in_reading
def item_add(request, pk):
    user = request.user
    programme = _programme_or_404(user, pk)
    form = ItemForm(request.POST or None, initial=_revision(programme))

    def apply(data):
        programme_services.add_item(
            actor=user,
            programme=programme,
            expected_revision=data["expected_revision"],
            **_item_values(data),
        )

    return _form(
        request,
        programme,
        form,
        title="Add an item",
        submit_label="Add item",
        apply=apply,
        success="Item added.",
        notes=[
            "Audits are planned from an item once a supervisor approves the programme with it.",
            *_changed_note(programme),
        ],
        anchor="coverage-heading",
        allowed=programme_services.can_keep(user),
        refusal=programme_services.KEEPER,
        keep=_key(programme.pk, "item-add"),
    )


def _stale(item):
    """What a form of `item` drawn from an earlier reading says: that the item was removed, when it
    was (as the service says first), otherwise that the programme changed."""
    return programme_services.ITEM_GONE if item.removed_at else programme_services.STALE


def _programme_and_item(user, pk, item_pk):
    """The programme and its item, read in one statement (404 while the module is off): a removal
    committed meanwhile is seen in both or in neither, so a form posted from before it is told."""
    selectors.staff_programmes(user)  # the module's switch and the reader's role
    item = (
        ProgrammeItem.objects.select_related("programme__created_by", "removed_by")
        .filter(programme_id=pk, pk=item_pk)
        .first()
    )
    if item is None:
        raise Http404("No such item.")
    return item.programme, item


@login_required
@_drawn_in_reading
def item_edit(request, pk, item_pk):
    user = request.user
    programme, item = _programme_and_item(user, pk, item_pk)
    approved = item.approved_in is not None
    form = ItemForm(
        request.POST or None,
        approved=approved,
        initial={
            **_revision(programme),
            "area": item.area,
            "processes": item.processes,
            "requirements": item.requirements,
            "audits_due": item.audits_due,
            "factors": list(item.factors),
            "reason": item.reason,
        },
    )

    def apply(data):
        programme_services.update_item(
            actor=user,
            programme=programme,
            expected_revision=data["expected_revision"],
            item=item,
            change_reason=data.get("change_reason", ""),
            **_item_values(data),
        )

    return _form(
        request,
        programme,
        form,
        title=f"Edit item {item.number}",
        submit_label="Save item",
        apply=apply,
        success="Item saved.",
        notes=_changed_note(programme),
        extra={"item": item},
        anchor=f"item-{item.number}",
        unavailable=programme_services.ITEM_GONE if item.removed_at else "",
        stale=_stale(item),
        allowed=programme_services.can_keep(user),
        refusal=programme_services.KEEPER,
        keep=_key(programme.pk, "item", item.pk, "edit"),
    )


@login_required
@_drawn_in_reading
def item_remove(request, pk, item_pk):
    user = request.user
    programme, item = _programme_and_item(user, pk, item_pk)
    form = ReasonForm(request.POST or None, initial=_revision(programme))

    def apply(data):
        programme_services.remove_item(
            actor=user,
            programme=programme,
            expected_revision=data["expected_revision"],
            item=item,
            reason=data["reason"],
        )

    return _form(
        request,
        programme,
        form,
        title=f"Remove item {item.number}",
        submit_label="Remove item",
        destructive=True,
        apply=apply,
        success="Item removed.",
        notes=[
            "The item stays on the programme's page as removed, with your reason. Audits planned "
            "from it keep it on their plan, and no new audit is planned from it.",
            *_changed_note(programme),
        ],
        extra={"item": item},
        anchor="coverage-heading",
        unavailable=programme_services.ITEM_GONE if item.removed_at else "",
        stale=_stale(item),
        allowed=programme_services.can_keep(user),
        refusal=programme_services.KEEPER,
        keep=_key(programme.pk, "item", item.pk, "remove"),
    )


# ------------------------------------------------------------------------------ approval


def _approval_reading(user, pk):
    """One reading of the approval page. The signer is the account as read now, not as the request
    began: a page drawn again after a refusal shows, and checks, the name the signing would
    hold."""
    from accounts.models import User

    programme = _programme_or_404(user, pk)
    signer = User.objects.filter(pk=user.pk).first() or user
    return Closing(
        record=programme,
        facts=programme_services.approval_facts(programme),
        signer=signer,
        unavailable=programme_services.approve_refusal(programme, user=user),
        allowed=programme_services.can_approve(user),
        url=_url(programme),
    )


@login_required
@_drawn_in_reading
def programme_approve(request, pk):
    user = request.user

    def sign(programme, data, proof, request_ref):
        programme_services.approve(
            actor=user,
            programme=programme,
            expected_revision=data["expected_revision"],
            proof=proof,
            shown_digest=data["shown_digest"],
            request_ref=request_ref,
        )

    return _closing_response(
        request,
        partial(_approval_reading, user, pk),
        form_class=SignForm,
        close=sign,
        stale=programme_services.STALE,
        refusal=programme_services.APPROVER,
        success="Programme approved.",
        keep="",
        template="internal_audits/programme_sign.html",
        context=lambda state: {
            "programme": state.record,
            "page_title": "Approve programme",
            "submit_label": "Approve programme",
            "crumbs": _crumbs(state.record, "Approve programme"),
        },
    )


@login_required
@_drawn_in_reading
def programme_revision(request, pk, number):
    """One approved revision as its sign-off holds it: what was signed, by whom and when."""
    user = request.user
    programme = _programme_or_404(user, pk)
    approval = ProgrammeApproval.objects.filter(programme=programme, number=number).first()
    if approval is None:
        raise Http404("No such revision.")
    sign_off = SignOff.objects.filter(pk=approval.sign_off_id).first()
    record = _signed(approval, sign_off, programme)
    title = f"Revision {approval.number}"
    return render(
        request,
        "internal_audits/programme_revision.html",
        {
            "programme": programme,
            "approval": approval,
            "sign_off": sign_off,
            "facts": record,
            "page_title": title,
            "crumbs": _crumbs(programme, title),
        },
    )
