"""Reads of nonconformances. Every page, list, count and lookup of the module starts here: the
reader must be a staff account and the module on (404 otherwise, so its addresses do not exist
while it is off). Every staff role reads every record. A linked ticket shows only to a reader who
may read that ticket now (desk.selectors.staff_requests); one in a restricted category the
reader cannot open is left out without a trace. A record's files are read by every staff role; a
withdrawn file's content only by a supervisor (readable_file)."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from accounts.roles import ROLES, has_role, require_staff
from attachments import scanning
from core.modules import enabled_for, is_enabled, require_enabled
from desk.permissions import is_supervisor
from desk.selectors import staff_requests

from .models import (
    ACTIVE_STATUSES,
    ActionStatus,
    CorrectiveAction,
    ExternalLink,
    FileDownload,
    Nonconformance,
    RecordFile,
    RecordFileBlob,
    Relation,
    TicketLink,
)

MODULE = "nonconformance"


def staff_nonconformances(user):
    require_staff(user)
    require_enabled(MODULE)
    return Nonconformance.objects.all()


def staff_actions(user):
    """Actions of every record, for the actions list."""
    require_staff(user)
    require_enabled(MODULE)
    return CorrectiveAction.objects.all()


def laboratory_today():
    """Today in the laboratory's time zone (settings.TIME_ZONE), whatever zone is active: due
    dates are laboratory dates, on the lists and on the dashboard rows that count them."""
    return timezone.localdate(timezone.now(), timezone.get_default_timezone())


def overdue(actions, today=None):
    """Open actions whose due date has passed (laboratory dates, core.due)."""
    today = today or laboratory_today()
    return actions.filter(status=ActionStatus.OPEN, due_on__lt=today)


def with_action_counts(records, today=None):
    """Annotate `open_actions` and `overdue_actions` booleans for list rows."""
    today = today or laboratory_today()
    open_actions = CorrectiveAction.objects.filter(
        nonconformance=OuterRef("pk"), status=ActionStatus.OPEN
    )
    return records.annotate(
        has_open_actions=Exists(open_actions),
        has_overdue_actions=Exists(open_actions.filter(due_on__lt=today)),
    )


def mine(records, user):
    """Records `user` owns or holds an open action on."""
    holds = CorrectiveAction.objects.filter(
        nonconformance=OuterRef("pk"), status=ActionStatus.OPEN, assignee=user
    )
    return records.filter(Q(owner=user) | Exists(holds))


def active(records):
    return records.filter(status__in=ACTIVE_STATUSES)


def linked_tickets(user, nc, include_removed=False):
    """The record's current ticket links that `user` may read now, oldest first (with removed
    ones too when `include_removed`)."""
    links = TicketLink.objects.filter(nonconformance=nc)
    if not include_removed:
        links = links.filter(removed_at__isnull=True)
    return (
        links.filter(request__in=staff_requests(user).values("pk"))
        .select_related("request", "added_by")
        .order_by("added_at", "pk")
    )


def external_links(nc, include_removed=False):
    """The record's linked records in other systems, oldest first, current ones only unless
    `include_removed`. The caller has read the record through staff_nonconformances: every staff
    role reads them (none is person-level)."""
    links = ExternalLink.objects.filter(nonconformance=nc)
    if not include_removed:
        links = links.filter(removed_at__isnull=True)
    return links.select_related("link", "link__system", "added_by").order_by("added_at", "pk")


def related_records(nc, include_removed=False):
    """The record's links to other nonconformances, oldest first, current ones only unless
    `include_removed`, each with `other` (the other record) and `direction`: "related",
    "recurrence_of" (this record is a recurrence of the other) or "recurred_in" (the other is a
    recurrence of this one). The caller has read the record through staff_nonconformances."""
    record = getattr(nc, "pk", nc)
    rows = Relation.objects.filter(Q(earlier_id=record) | Q(later_id=record))
    if not include_removed:
        rows = rows.filter(removed_at__isnull=True)
    rows = list(
        rows.select_related("earlier", "later", "added_by", "removed_by").order_by("added_at", "pk")
    )
    for row in rows:
        this_is_later = row.later_id == record
        row.other = row.earlier if this_is_later else row.later
        if row.kind == "related":
            row.direction = "related"
        else:
            row.direction = "recurrence_of" if this_is_later else "recurred_in"
    return rows


def related_record(user, nc_pk, relation_pk):
    """(record, relation): one of record `nc_pk`'s links to another nonconformance, current or
    removed, shaped as related_records shapes it, read in one statement with both records, so a
    form's revision and the link it names come from the same moment; or (None, None). Staff only;
    404 while the module is off."""
    records = staff_nonconformances(user)
    row = (
        Relation.objects.filter(pk=relation_pk)
        .filter(Q(earlier_id=nc_pk) | Q(later_id=nc_pk))
        .filter(Q(earlier__in=records) & Q(later__in=records))
        .select_related("earlier", "later", "earlier__owner", "later__owner", "added_by")
        .first()
    )
    if row is None:
        return None, None
    this_is_later = row.later_id == nc_pk
    record = row.later if this_is_later else row.earlier
    row.other = row.earlier if this_is_later else row.later
    if row.kind == "related":
        row.direction = "related"
    else:
        row.direction = "recurrence_of" if this_is_later else "recurred_in"
    return record, row


def matching(records, term):
    """`records` whose number, title or area contains `term`, or that carry a current linked record
    whose identifier is `term` exactly, ignoring case (as a ticket's Find matches its links). An
    empty term matches every record."""
    term = (term or "").strip()
    if not term:
        return records
    linked = ExternalLink.objects.filter(
        nonconformance=OuterRef("pk"), removed_at__isnull=True, link__identifier__iexact=term
    )
    return records.filter(
        Q(number__icontains=term)
        | Q(title__icontains=term)
        | Q(area__icontains=term)
        | Exists(linked)
    )


def carrying(link):
    """The records that carry `link` now or did, oldest first, with their linked-record rows: for
    the link's own page, whose reader the caller has checked (module_on_for)."""
    return (
        ExternalLink.objects.filter(link=link)
        .select_related("nonconformance", "added_by", "removed_by")
        .order_by("added_at", "pk")
    )


WITHDRAWN_FILE = "This file was withdrawn; only a supervisor can download it."


def files(nc):
    """The record's files, withdrawn ones included, oldest first. The caller has read the record
    through staff_nonconformances."""
    return scanning.with_scan_state(
        # The bytes are in another table (RecordFileBlob): nothing here loads them.
        RecordFile.objects.filter(nonconformance=nc)
        .select_related("added_by", "withdrawn_by")
        .order_by("added_at", "pk")
    )


def readable_file(user, nc_id, file_id):
    """The file `user` may download, or RecordFile.DoesNotExist (the view's 404): a file of record
    `nc_id`, read by a staff account while the module is on. A withdrawn file only for a
    supervisor (PermissionDenied for other staff, who can see that it exists). The role and the
    switch are checked before any lookup, so an account without a role learns nothing about which
    files exist."""
    records = staff_nonconformances(user)
    record_file = (
        RecordFile.objects.select_related("nonconformance")
        .filter(pk=file_id, nonconformance_id=nc_id, nonconformance__in=records)
        .first()
    )
    if record_file is None:
        raise RecordFile.DoesNotExist
    if record_file.withdrawn_at is not None and not is_supervisor(user):
        raise PermissionDenied(WITHDRAWN_FILE)
    return record_file


def file_bytes(record_file):
    """The bytes of one file the caller has already authorized."""
    try:
        data = RecordFileBlob.objects.values_list("data", flat=True).get(file=record_file)
    except ObjectDoesNotExist as error:
        raise RecordFile.DoesNotExist from error
    scanning.require_available(record_file, data)
    return data


DOWNLOADS_PAGE_SIZE = 25


def newest_download(nc):
    """The id of the record's newest file download, or 0: what a first page is drawn as of."""
    return (
        FileDownload.objects.filter(nonconformance=nc).order_by("-id").values_list("id", flat=True)
    ).first() or 0


def downloads_page(nc, number, upto):
    """Page `number` (as typed: Django's get_page settles anything else) of the downloads of the
    record's files with an id up to `upto`, newest first, each with its file and the account as it
    stands now (a record keeps the account's id, not its name; None for an account no longer
    there). The pages of one reading are all drawn as of the first (its `upto` travels in the
    pager's links), so downloads recorded since never move a row to the next page."""
    from accounts.models import User

    records = (
        FileDownload.objects.filter(nonconformance=nc, id__lte=upto)
        .select_related("file")
        .order_by("-id")
    )
    page = Paginator(records, DOWNLOADS_PAGE_SIZE).get_page(number)
    rows = list(page.object_list)
    scanning.preload(row.file for row in rows)
    accounts = User.objects.in_bulk({row.account_id for row in rows})
    for row in rows:
        row.person = accounts.get(row.account_id)
    page.object_list = rows
    return page


def module_on_for(user, request=None):
    """Whether pages outside the module (a ticket, the menu) show its records to `user`; with
    `request`, in that request's one reading of the switch (core.modules.states_for)."""
    return has_role(user, *ROLES) and (
        enabled_for(request, MODULE) if request is not None else is_enabled(MODULE)
    )


def linked_records(request):
    """The records currently linked to a ticket, oldest first. The caller has authorized the
    ticket and checked the module's switch once for its page."""
    return (
        Nonconformance.objects.filter(
            ticket_links__request=request, ticket_links__removed_at__isnull=True
        )
        .distinct()
        .order_by("raised_at", "pk")
    )


def for_ticket(user, request):
    """The records currently linked to a ticket, for its page: none while the module is off. The
    caller has already authorized the ticket (staff_requests)."""
    if not module_on_for(user):
        return Nonconformance.objects.none()
    return (
        Nonconformance.objects.filter(
            ticket_links__request=request, ticket_links__removed_at__isnull=True
        )
        .distinct()
        .order_by("raised_at", "pk")
    )
