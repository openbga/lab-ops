"""The six lists of the audit review workspace and what each row of them shows.

Changes are the change history (core.models.AuditEvent), Access records the record of sensitive
reads (core.models.AccessRecord), Sign-ins each account's sign-in history (accounts.models.
SignInEvent), Assistants the history of assistant connections and requests
(assistants.models.Activity), Inbound API the history of calls from external systems
(inbound.models.Activity) and Workspace use this workspace's own record of its use
(audit_review.models.WorkspaceUse). Each uses the filters in audit_review.forms, newest first,
and every page and export of one reading is drawn as of the moment its first page was (`upto`).
The People tab (audit_review.people) counts the same records by person, and each of its counts
opens the list filtered to the rows it counted.

A row says who did what to which record and when, and never what was shown or changed: no snapshot
of a change, no reason, text, value, file name or key, as the ticket's own pages keep them. Names
are read as they stand now (a record keeps an account's id, not its name). A ticket is shown by its
number and its client organization. With region or team access on, ReviewScope limits the lists
and exports to tickets and clients the reader can see now. The browser and address of a sign-in
of a shared demonstration account (one whose credentials are locked) are left out: they may be
another visitor's.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import CharField, Exists, Prefetch, Q
from django.db.models.fields.json import KT
from django.db.models.functions import Cast
from django.utils import timezone

from accounts import signin_history
from accounts.models import SignInEvent
from accounts.roles import ROLES, expand_roles
from accounts.session_list import browser_label
from agreements import selectors as agreement_selectors
from agreements.models import Agreement, AgreementFile
from agreements.models import Review as AgreementReview
from approvals.models import Reminder
from assistants.models import Activity, Disclosure
from attachments.models import Attachment
from checklists.onboarding import selectors as onboarding
from checklists.onboarding.models import OnboardingRun, OnboardingStep
from clients.models import ClientContact, ClientSite, PortalAccess
from continuity import selectors as continuity
from core.ids import whole_number
from core.models import AccessKind, AccessRecord, AuditEvent, LabModule
from core.templatetags.ui import action_label
from desk import opened, supply_stock
from desk.models import (
    EMERGENCY_PREFIX,
    ComplaintReview,
    EmergencyAccess,
    RequestEntry,
)
from desk.permissions import SUPERVISOR_ROLES
from desk.selectors import review_requests, staff_requests, ticket_limits_enabled, ticket_limits_off
from inbound.models import Activity as InboundActivity
from inbound.models import Scope as InboundScope
from internal_audits.models import ExaminedKind
from inventory import services as inventory
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from nonconformance.models import Nonconformance
from pickups.models import Schedule as PickupSchedule
from privacy import incident_selectors
from privacy.models import Disclosure as PrivacyDisclosure
from privacy.models import PrivacyRequest, Verification
from privacy.permissions import can_work
from region_access.clients import staff_clients
from region_access.scope import unrestricted_regions
from request_forms.models import FilledForm
from request_forms.stock_models import SupplyStockCount
from service_levels.models import BusinessCalendar, RequestClock
from teams.models import Team
from ticket_mail import policy as mail_policy
from training.declarations.models import (
    DeclarationAssignment,
    DeclarationResponse,
    DeclarationReview,
)
from training.personnel import selectors as personnel
from training.personnel.models import Credential, CredentialFile, PersonnelFile

from . import hours, inbound
from .models import (
    ACCESS_NUMBER_PREFIX,
    AccessReview,
    Review,
    ReviewSchedule,
    Source,
    UseKind,
    WorkspaceUse,
)

PAGE_SIZE = 50
# An export holds at most this many rows; a larger result is narrowed first.
EXPORT_LIMIT = 10_000
NOT_SHOWN = "Not shown: shared demonstration account"
NOT_SHOWN_GONE = "Not shown: the account no longer exists"
NOT_RECORDED = "Not recorded"
CAPABILITIES_CALL = "capabilities"


@dataclass(frozen=True)
class Column:
    label: str
    # The label of the line under the cell's text, given its own column in an export.
    note: str = ""
    # Shown as an identifier (the request ID).
    code: bool = False


@dataclass
class Cell:
    text: str
    note: str = ""
    # Shown as an identifier (its column's `code`, set by describe).
    code: bool = False
    # Nothing was recorded for it: shown muted.
    missing: bool = False


@dataclass
class Row:
    occurred_at: datetime
    person: str
    username: str
    cells: list = field(default_factory=list)


# What each list's rows and exports hold after When and Person.
COLUMNS = {
    Source.CHANGES: (
        Column("Action"),
        Column("Record", note="Client organization"),
        Column("Request ID", code=True),
    ),
    Source.ACCESS: (
        Column("What", note="Detail"),
        Column("Capacity"),
        Column("Ticket", note="Client organization"),
        Column("Request ID", code=True),
    ),
    Source.SIGN_INS: (
        Column("Event", note="Details"),
        Column("Browser"),
        Column("Address"),
        Column("Client organization"),
    ),
    Source.ASSISTANTS: (
        Column("Assistant", note="Connection"),
        Column("Event", note="Operation"),
        Column("Outcome", note="Ended by"),
        Column("Record or rows", note="Client organization"),
        Column("Information"),
        Column("Request ID", code=True),
    ),
    Source.INBOUND: (
        Column("Token ID", code=True),
        Column("Operation", note="Scope"),
        Column("Outcome", note="HTTP status"),
        Column("Records"),
        Column("Request ID", code=True),
    ),
    Source.USES: (
        Column("What", note="List"),
        Column("Filters"),
        Column("Rows"),
        Column("Request ID", code=True),
    ),
}

# Which filters each list has (audit_review.forms.ReviewFilter).
FILTERS = {
    Source.CHANGES: (
        "person",
        "organization",
        "action",
        "ticket",
        "outside_hours",
        "date_from",
        "date_to",
    ),
    Source.ACCESS: (
        "person",
        "organization",
        "action",
        "ticket",
        "outside_hours",
        "date_from",
        "date_to",
    ),
    Source.SIGN_INS: ("person", "organization", "action", "outside_hours", "date_from", "date_to"),
    Source.ASSISTANTS: (
        "person",
        "organization",
        "action",
        "outcome",
        "disclosure",
        "ticket",
        "outside_hours",
        "date_from",
        "date_to",
    ),
    Source.INBOUND: (
        "system",
        "organization",
        "action",
        "outcome",
        "ticket",
        "outside_hours",
        "date_from",
        "date_to",
    ),
    Source.USES: ("person", "action", "date_from", "date_to"),
}

# Choices of the Event and What filters that stand for several kinds at once: what the People tab
# (audit_review.people) counts in one column. Their codes are not kinds.
FAILED_ATTEMPTS = "failed_or_refused"
PATIENT_INFORMATION = "patient_information"
PATIENT_SENT = "patient_sent"
PATIENT_KINDS = (AccessKind.PATIENT_ANSWER, AccessKind.PERSON_KEY)
FAILED_KINDS = (
    SignInEvent.Kind.REFUSED,
    SignInEvent.Kind.FAILED,
    SignInEvent.Kind.LOCKED_OUT,
    SignInEvent.Kind.REAUTHENTICATION_FAILED,
    SignInEvent.Kind.SIGNING_REFUSED,
)
GROUPS = {
    Source.SIGN_INS: {
        FAILED_ATTEMPTS: (
            "Any failed or refused attempt",
            Q(kind__in=FAILED_KINDS),
        ),
    },
    Source.ACCESS: {
        PATIENT_INFORMATION: (
            "Any patient information shown",
            Q(kind__in=PATIENT_KINDS, assistant_connection_id__isnull=True),
        ),
        PATIENT_SENT: (
            "Patient information sent to assistants",
            Q(kind__in=PATIENT_KINDS, assistant_connection_id__isnull=False),
        ),
        "assistant": (
            "Any read through an assistant",
            Q(assistant_connection_id__isnull=False),
        ),
    },
}

MODELS = {
    Source.CHANGES: AuditEvent,
    Source.ACCESS: AccessRecord,
    Source.SIGN_INS: SignInEvent,
    Source.ASSISTANTS: Activity,
    Source.INBOUND: InboundActivity,
    Source.USES: WorkspaceUse,
}

# The column naming the account, for each list.
ACCOUNT = {
    Source.CHANGES: "actor_id",
    Source.ACCESS: "account_id",
    Source.SIGN_INS: "user_id",
    Source.ASSISTANTS: "account_id",
    Source.USES: "account_id",
}


def action_choices(source, scope=None):
    """The Action filter's choices for `source`. For Changes, the actions recorded so far. For
    Access records and Sign-ins, each kind, then the choices that stand for several (GROUPS)."""
    groups = [(code, label) for code, (label, _condition) in GROUPS.get(source, {}).items()]
    if source == Source.ACCESS:
        return [*AccessKind.choices, *groups]
    if source == Source.SIGN_INS:
        return [*SignInEvent.Kind.choices, *groups]
    if source == Source.ASSISTANTS:
        return list(Activity.Action.choices)
    if source == Source.INBOUND:
        return [(CAPABILITIES_CALL, "Capabilities"), *InboundScope.choices]
    if source == Source.USES:
        return list(UseKind.choices)
    codes = (
        records_for(source, scope).order_by("action").values_list("action", flat=True).distinct()
    )
    return [(code, action_label(code)) for code in codes]


# ------------------------------------------------------------------------------ reading


def newest(source, scope=None):
    """What a first page of `source` is drawn as of (`upto`): for a list whose rows have ids given
    out in the order they are written (access records, sign-in events, workspace uses), the newest
    id now, or 0; for Changes, whose ids are random, the moment now, in whole microseconds since
    the epoch, by the application's clock, which also times each change event. An id, not a time,
    where there is one: a sign-out by a session limit is written with the earlier moment the limit
    passed."""
    if source == Source.CHANGES:
        return to_marker(timezone.now())
    return records_for(source, scope).order_by("-pk").values_list("pk", flat=True).first() or 0


def to_marker(moment):
    # Whole microseconds, exactly, however far from 1970 (no floating point).
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


def from_marker(marker):
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=marker)


def rows_for(source, cleaned, upto, scope=None):
    """The records of `source` the filters `cleaned` (ReviewFilter.cleaned_data) select, as of
    `upto` (newest), newest first."""
    records = records_for(source, scope)
    if source == Source.CHANGES:
        records = records.filter(occurred_at__lte=from_marker(upto))
    else:
        records = records.filter(pk__lte=upto)
    if person := cleaned.get("person"):
        records = records.filter(**{ACCOUNT[source]: person.pk})
    if action := cleaned.get("action"):
        if source == Source.INBOUND:
            records = records.filter(scope="" if action == CAPABILITIES_CALL else action)
        elif group := GROUPS.get(source, {}).get(action):
            records = records.filter(group[1])
        else:
            records = records.filter(**{_ACTION_FIELD[source]: action})
            if source == Source.ACCESS and action in PATIENT_KINDS:
                # These two individual choices say "Shown". A separate choice
                # covers both kinds of disclosure to an assistant.
                records = records.filter(assistant_connection_id__isnull=True)
    if start := cleaned.get("date_from"):
        records = records.filter(occurred_at__gte=_day_start(start))
    if (end := cleaned.get("date_to")) and end < date.max:  # date.max: no later day to stop at
        records = records.filter(occurred_at__lt=_day_start(end + timedelta(days=1)))
    if calendar := cleaned.get("outside_hours"):
        # The form accepts it only with both dates (audit_review.forms.ReviewFilter).
        opening = hours.open_hours(calendar, cleaned["date_from"], cleaned["date_to"])
        records = records.alias(outside=hours.Outside("occurred_at", opening)).filter(outside=True)
    ticket = cleaned.get("ticket")
    organization = cleaned.get("organization")
    if source == Source.CHANGES:
        if ticket is not None:
            records = records.filter(ticket_objects(scope.tickets.filter(pk=ticket.pk)))
        if organization is not None:
            records = records.filter(
                organization_objects(
                    scope.clients.filter(pk=organization.pk),
                    scope.tickets.filter(client=organization),
                    include_private=True,
                )
            )
    elif source == Source.ASSISTANTS:
        if outcome := cleaned.get("outcome"):
            records = records.filter(outcome=outcome)
        if disclosure := cleaned.get("disclosure"):
            records = records.filter(classes__contains=[disclosure])
        if ticket is not None:
            records = records.filter(object_type="desk.servicerequest", object_id=str(ticket.pk))
        if organization is not None:
            records = records.filter(
                Q(object_type="clients.client", object_id=str(organization.pk))
                | Q(
                    object_type="desk.servicerequest",
                    object_id__in=_text_ids(scope.tickets.filter(client=organization)),
                )
            )
    elif source == Source.INBOUND:
        if system := cleaned.get("system"):
            records = records.filter(token__connection__system=system)
        if outcome := cleaned.get("outcome"):
            records = records.filter(outcome=outcome)
        if ticket is not None:
            records = records.filter(ticket_ids__contains=[ticket.pk])
        if organization is not None:
            records = records.filter(
                Exists(
                    inbound.matching_targets(
                        scope.inbound_tickets.filter(client=organization), "ticket_ids"
                    )
                )
            )
    elif source == Source.ACCESS:
        if ticket is not None:
            records = records.filter(ticket_id=ticket.pk)
        if organization is not None:
            records = records.filter(
                ticket_id__in=scope.tickets.filter(client=organization).values("pk")
            )
    elif source == Source.SIGN_INS and organization is not None:
        records = records.filter(
            user_id__in=get_user_model().objects.filter(client=organization).values("pk")
        )
    return records.order_by("-occurred_at", "-pk")


_ACTION_FIELD = {
    Source.CHANGES: "action",
    Source.ACCESS: "kind",
    Source.SIGN_INS: "kind",
    Source.ASSISTANTS: "action",
    Source.USES: "kind",
}


def _day_start(day):
    """The first instant of `day` or later in the deployment's time zone, as the dates on the page
    read: its midnight; the first one where the clocks went back across midnight; the moment the
    clocks jumped where they went forward past midnight; the next day's start for a day the
    calendar skipped. A day is the time from its start to the next day's: rows in an hour repeated
    across midnight belong to the later day, whatever date they show."""
    zone = timezone.get_current_timezone()
    midnight = datetime.combine(day, time.min)
    try:
        # The two readings of local midnight differ only where it is missing or repeated; the
        # start lies between them (searched to the microsecond).
        earlier, later = sorted(
            midnight.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1)
        )
        if earlier.astimezone(zone).date() >= day:
            return earlier
        step = timedelta(microseconds=1)
        while later - earlier > step:
            middle = earlier + (later - earlier) / 2
            if middle.astimezone(zone).date() >= day:
                later = middle
            else:
                earlier = middle
        return later
    except OverflowError:  # the first or last day the calendar holds
        return timezone.make_aware(midnight)


def _text_ids(queryset):
    return queryset.annotate(text_id=Cast("pk", output_field=CharField())).values("text_id")


# Change events about a ticket: on the ticket itself or one of its parts (its entries, complaint
# record, files, links, form and service clock), by the part's model.
PRIVATE_PARTS = {
    model._meta.label_lower: (model, "ticket__in")
    for model in (PrivacyDisclosure, PrivacyRequest, Verification)
}
TICKET_PARTS = {
    **PRIVATE_PARTS,
    "desk.requestentry": (RequestEntry, "request__in"),
    "desk.complaintreview": (ComplaintReview, "request__in"),
    "attachments.attachment": (Attachment, "request__in"),
    "links.linkattachment": (LinkAttachment, "request__in"),
    "request_forms.filledform": (FilledForm, "request__in"),
    "service_levels.requestclock": (RequestClock, "request__in"),
    "desk.emergencyaccess": (EmergencyAccess, "ticket__in"),
    "approvals.reminder": (Reminder, "attempt__ticket__in"),
}
# The column naming each part's ticket, where it is not `request_id`.
TICKET_COLUMNS = {
    **dict.fromkeys(PRIVATE_PARTS, "ticket_id"),
    "desk.emergencyaccess": "ticket_id",
    "approvals.reminder": "attempt__ticket_id",
}


def ticket_objects(tickets):
    """Change events on the tickets of `tickets` (a ServiceRequest queryset) or one of their parts
    (TICKET_PARTS)."""
    condition = Q(object_type="desk.servicerequest", object_id__in=_text_ids(tickets))
    for object_type, (model, lookup) in TICKET_PARTS.items():
        condition |= Q(
            object_type=object_type,
            object_id__in=_text_ids(model.objects.filter(**{lookup: tickets.values("pk")})),
        )
    return condition


CLIENT_PARTS = dict.fromkeys(
    (ClientContact, ClientSite, PortalAccess, LinkAttachment, get_user_model()), "client"
)
PRIVATE_CLIENT_PARTS = {
    Agreement: "client",
    AgreementFile: "agreement__client",
    AgreementReview: "agreement__client",
    OnboardingRun: "client",
    OnboardingStep: "run__client",
}


def organization_objects(clients, tickets, *, include_private=False):
    """Only the organization filter also matches separately authorized private records."""
    condition = ticket_objects(tickets)
    condition |= Q(object_type="clients.client", object_id__in=_text_ids(clients))
    parts = CLIENT_PARTS | PRIVATE_CLIENT_PARTS if include_private else CLIENT_PARTS
    for model, path in parts.items():
        condition |= Q(
            object_type=model._meta.label_lower,
            object_id__in=_text_ids(model.objects.filter(**{f"{path}__in": clients})),
        )
    return condition


ADMIN_EVENTS = (
    Q(object_type="attachments.scanrequest")
    | Q(action="attachment.scan_completed")
    | Q(object_type__startswith="retention.")
    | Q(action__startswith="retention.")
)
ADMIN_FILTERS = Q(source=Source.CHANGES, filters__has_key="action") & (
    Q(filters__action="attachment.scan_completed") | Q(filters__action__startswith="retention.")
)
SUPPLY_STOCK_EVENTS = Q(object_type=SupplyStockCount._meta.label_lower)
SUPPLY_STOCK_FILTERS = Q(
    source=Source.CHANGES, filters__has_key="action", filters__action__startswith="supply_stock."
)
INVENTORY_EVENTS = Q(object_type__startswith="inventory.") | Q(action__startswith="inventory.")
INVENTORY_FILTERS = Q(
    source=Source.CHANGES, filters__has_key="action", filters__action__startswith="inventory."
)

PICKUP_EVENTS = Q(object_type__startswith="pickups.") | Q(action__startswith="pickups.")
PICKUP_FILTERS = Q(
    source=Source.CHANGES, filters__has_key="action", filters__action__startswith="pickups."
)
CONTINUITY_EVENTS = Q(object_type__startswith="continuity.") | Q(action__startswith="continuity.")
CONTINUITY_FILTERS = Q(
    source=Source.CHANGES, filters__has_key="action", filters__action__startswith="continuity."
)
AGREEMENT_EVENTS = Q(object_type__startswith="agreements.") | Q(action__startswith="agreements.")
ONBOARDING_EVENTS = Q(object_type__startswith="checklists.onboarding") | Q(
    action__startswith="checklists.onboarding_"
)
AGREEMENT_FILTERS = Q(
    source=Source.CHANGES, filters__has_key="action", filters__action__startswith="agreements."
)
ONBOARDING_FILTERS = Q(
    source=Source.CHANGES,
    filters__has_key="action",
    filters__action__startswith="checklists.onboarding_",
)


PERSONNEL_PARTS = {
    DeclarationAssignment: "person__in",
    DeclarationResponse: "assignment__person__in",
    DeclarationReview: "response__assignment__person__in",
    PersonnelFile: "person__in",
    Credential: "person__in",
    CredentialFile: "credential__person__in",
}
PERSONNEL_EVENTS = Q(object_type__in=[model._meta.label_lower for model in PERSONNEL_PARTS])
POSITION_CHANGE = "training.position_changed"
PERSONNEL_FILTERS = Q(source=Source.CHANGES, filters__has_key="action") & (
    Q(filters__action__startswith="training.credential_")
    | Q(filters__action__startswith="training.declaration_")
    | Q(filters__action__in=["training.supervisor_changed", POSITION_CHANGE])
)


def _personnel_events(reader):
    # An export uses a shared action name. Match the immutable subject through
    # the event's object, never through the actor who made the change.
    people = personnel.audit_subjects(reader)
    allowed = ~PERSONNEL_EVENTS
    for model, lookup in PERSONNEL_PARTS.items():
        allowed |= Q(
            object_type=model._meta.label_lower,
            object_id__in=_text_ids(model.objects.filter(**{lookup: people})),
        )
    return allowed & (
        ~Q(action=POSITION_CHANGE)
        | Exists(LabModule.objects.filter(key="documents", is_enabled=True))
    )


MAIL_EVENTS = Q(action__startswith="ticket_mail.") | Q(object_type__startswith="ticket_mail.")
MAIL_FILTERS = Q(
    source=Source.CHANGES,
    filters__has_key="action",
    filters__action__startswith="ticket_mail.",
)


class ReviewScope:
    """One authorized workspace reading. Even an old page or CSV link reads today's scope."""

    def __init__(self, reader, *, enabled=None):
        from .access_reviews import visible_reviews

        roles = expand_roles(group.name for group in reader.groups.all())
        self.ticket_limits = ticket_limits_enabled() if enabled is None else enabled
        # Existing privacy tickets stay protected after the module is turned off.
        # Reviewers retain their usual access to other tickets when both team
        # and location limits are off.
        self.reader = reader
        self.roles = roles
        if hasattr(reader, "privacy_state"):
            self.privacy_state = reader.privacy_state
        else:
            self.privacy_state = (
                LabModule.objects.filter(key="privacy").values_list("is_enabled", flat=True).first()
            )
        self.enabled = self.ticket_limits or self.privacy_state is not None
        self.tickets = review_requests(reader, roles=roles)
        self.clients = staff_clients(reader, roles=roles)
        # Private record events and API activity need ordinary ticket access.
        self.ordinary_tickets = staff_requests(reader, roles=roles)
        self.inbound_tickets = self.ordinary_tickets.filter(
            Q(client__isnull=True) | Q(client__in=self.clients)
        )
        self.reviews = visible_reviews(reader, roles=roles)

    @cached_property
    def private_events(self):
        # Checks and disclosures can also belong to ordinary tickets. A reviewer
        # allowed to audit that ticket may still lack access to the private record.
        allowed = ~Q(action__startswith="privacy.") & ~Q(object_type__startswith="privacy.")
        if not self.privacy_state:
            return allowed
        if "admin" in self.roles:
            allowed |= Q(object_type__in=["privacy.checkmethod", "privacy.requestperiod"])
        if can_work(self.reader):
            for label, (model, _) in PRIVATE_PARTS.items():
                allowed |= Q(
                    object_type=label,
                    object_id__in=_text_ids(model.objects.filter(ticket__in=self.ordinary_tickets)),
                )
            allowed |= Q(
                action="privacy.accounting_exported",
                object_type="links.linkattachment",
                object_id__in=_text_ids(
                    LinkAttachment.objects.filter(request__in=self.ordinary_tickets)
                ),
            )
            if "supervisor" in self.roles:
                allowed |= Q(
                    object_type="privacy.incident",
                    object_id__in=_text_ids(incident_selectors.incidents(self.reader)),
                )
        return allowed

    @cached_property
    def agreement_and_onboarding_events(self):
        # History exports share an action. Use the record and its current
        # assignment, including for previous file versions and reviews.
        agreements = agreement_selectors.agreements(self.reader, roles=self.roles)
        runs = onboarding.runs(self.reader, roles=self.roles)
        allowed = ~(AGREEMENT_EVENTS | ONBOARDING_EVENTS)
        for records in (
            agreement_selectors.suppliers(self.reader),
            agreements,
            AgreementFile.objects.filter(agreement__in=agreements),
            AgreementReview.objects.filter(agreement__in=agreements),
            runs,
            OnboardingStep.objects.filter(run__in=runs),
        ):
            allowed |= Q(
                object_type=records.model._meta.label_lower, object_id__in=_text_ids(records)
            )
        return allowed

    @cached_property
    def mail_events(self):
        # Configuration history stays available to administrators even after
        # disabling mail. ReviewScope already holds the current staff roles.
        allowed = Q(pk__in=[])
        if "admin" in self.roles:
            allowed |= unrestricted_regions(self.reader) & Q(
                action="ticket_mail.configured", object_type="ticket_mail.mailbox"
            )
        if "supervisor" in self.roles:
            mailbox = mail_policy.active()
            if mailbox and mail_policy.can_review(self.reader):
                # The mailbox records receipts as a machine account. This exception
                # to the inbound API check applies only to its receipt events.
                allowed |= Q(
                    actor_id=mailbox.actor_id,
                    action="ticket_mail.received",
                    object_type="ticket_mail.receipt",
                )
                allowed |= Q(action="ticket_mail.read", object_type="ticket_mail.heldmessage")
                allowed |= Q(
                    action__in=("ticket_mail.released", "ticket_mail.dismissed"),
                    object_type="ticket_mail.review",
                )
        return AuditEvent.objects.filter(allowed)

    @cached_property
    def pickup_events(self):
        # A directory reader may know the organization through a single ticket
        # without holding the region for this particular pickup site.
        from pickups.services import sites_for

        schedules = PickupSchedule.objects.filter(site__in=sites_for(self.reader, roles=self.roles))
        return ~PICKUP_EVENTS | Q(
            object_type=PickupSchedule._meta.label_lower,
            object_id__in=_text_ids(schedules),
        )

    def administrative_scope(self):
        # These summaries have no owner reference on which to narrow access.
        # The retention register separately authorizes individual records.
        if "admin" not in self.roles:
            return Q(pk__in=[])
        return unrestricted_regions(self.reader)

    @cached_property
    def supply_stock_leads(self):
        return supply_stock.lead_memberships(self.reader)

    @cached_property
    def supply_stock_counts(self):
        clients = self.clients
        if self.roles.intersection(SUPERVISOR_ROLES):
            # A named catalog may be reachable only through a supervisor's ticket access.
            # Keep the ordinary directory scope if the reader loses the elevated role.
            elevated_roles = ("admin", *SUPERVISOR_ROLES)
            still_elevated = get_user_model().groups.through.objects.filter(
                user_id=self.reader.pk, group__name__in=elevated_roles
            )
            ordinary_clients = staff_clients(
                self.reader, roles=set(ROLES).difference(elevated_roles)
            )
            clients = ordinary_clients | clients.filter(Exists(still_elevated))
        return SupplyStockCount.objects.filter(
            laboratory_id__in=self.supply_stock_leads.values("team__laboratory_id"),
            item__in=supply_stock.available_items(self.reader, clients=clients),
        )

    @cached_property
    def supply_stock_events(self):
        return ~SUPPLY_STOCK_EVENTS | (
            SUPPLY_STOCK_EVENTS & Q(object_id__in=_text_ids(self.supply_stock_counts))
        )

    def changes(self):
        from nonconformance.trends import visible_trends

        records = (
            inbound.visible_changes(
                AuditEvent.objects.filter(
                    self.private_events,
                    _personnel_events(self.reader),
                    self.agreement_and_onboarding_events,
                    self.pickup_events,
                    self.supply_stock_events,
                    ~INVENTORY_EVENTS | Exists(inventory.readers(self.reader)),
                    ~ADMIN_EVENTS | self.administrative_scope(),
                    ~CONTINUITY_EVENTS | Exists(continuity.managers(self.reader)),
                ).exclude(MAIL_EVENTS),
                self.inbound_activity,
            )
            | self.mail_events
        )
        # A duplicate event refers to two tickets. Don't disclose a link or a
        # count of hidden duplicates, even through a saved export or a filter.
        ordinary = _text_ids(self.ordinary_tickets)
        records = records.alias(
            duplicate=KT("after__duplicate_id"),
            continuing=KT("after__duplicate_of_id"),
        ).filter(
            ~Q(action="request.duplicate_linked")
            | Q(object_id__in=ordinary, duplicate__in=ordinary),
            ~Q(action="request.status_changed", after__has_key="duplicate_of_id")
            | Q(object_id__in=ordinary, continuing__in=ordinary),
        )
        if not self.enabled:
            return records
        # A client can be visible while some of its tickets are not. Apply each
        # relationship to its own object, never widen a ticket through its client.
        managed = {"desk.servicerequest", *TICKET_PARTS, ExternalRecordLink._meta.label_lower}
        if self.ticket_limits:
            managed.update(model._meta.label_lower for model in CLIENT_PARTS)
            managed.update({"clients.client", AccessReview._meta.label_lower})
            allowed = ~Q(object_type__in=managed) | organization_objects(self.clients, self.tickets)
            allowed |= Q(
                object_type=get_user_model()._meta.label_lower,
                object_id__in=_text_ids(get_user_model().objects.filter(client__isnull=True)),
            )
            allowed |= Q(
                object_type=AccessReview._meta.label_lower, object_id__in=_text_ids(self.reviews)
            )
        else:
            # Keep historical events on accounts, clients and reviews unchanged.
            allowed = ~Q(object_type__in=managed) | ticket_objects(self.tickets)
            allowed |= Q(
                object_type="links.linkattachment",
                object_id__in=_text_ids(LinkAttachment.objects.filter(request__isnull=True)),
            )
        links = ExternalRecordLink.objects.filter(
            Q(attachments__request__in=self.tickets)
            | Q(attachments__client__in=self.clients)
            | Q(attachments__isnull=True)
        )
        allowed |= Q(
            object_type=ExternalRecordLink._meta.label_lower, object_id__in=_text_ids(links)
        )
        # A person-level link can be on more than one ticket. Each reveal is
        # specific to the ticket in the event, even if another copy is visible.
        # Quality records are shared. Their ticket and trend links still follow the
        # reader's scope, including a removal recorded in the old values.
        tickets = _text_ids(self.tickets)
        added_ticket = Q(action="nonconformance.ticket_linked") | Q(
            action="internal_audit.examined_added", after__kind=ExaminedKind.TICKET
        )
        removed_ticket = Q(action="nonconformance.ticket_unlinked") | Q(
            action="internal_audit.examined_removed", before__kind=ExaminedKind.TICKET
        )
        records = records.alias(
            revealed_ticket=KT("after__request"),
            linked_ticket=KT("after__request_id"),
            unlinked_ticket=KT("before__request_id"),
        ).filter(
            allowed,
            ~Q(action="external_link.person_revealed") | Q(revealed_ticket__in=tickets),
            ~added_ticket | Q(linked_ticket__in=tickets),
            ~removed_ticket | Q(unlinked_ticket__in=tickets),
        )
        if not self.ticket_limits:
            return records
        trends = _text_ids(visible_trends(self.tickets))
        return records.alias(linked_trend=KT("after__trend_id")).filter(
            ~Q(object_type="nonconformance.trend") | Q(object_id__in=trends),
            ~Q(action="capa.trend_linked") | Q(linked_trend__in=trends),
        )

    def assistant_accounts(self):
        """The same staff and portal accounts as in the reviewer’s directory."""
        return get_user_model().objects.filter(Q(client__isnull=True) | Q(client__in=self.clients))

    def assistants(self):
        # A connection can outlive the reader's access to its owner's organization.
        # A ticket of a visible organization can itself be out of scope.
        return Activity.objects.filter(
            Q(account__isnull=True) | Q(account__in=self.assistant_accounts()),
            ~Q(object_type="desk.servicerequest") | Q(object_id__in=_text_ids(self.tickets)),
            ~Q(object_type="clients.client") | Q(object_id__in=_text_ids(self.clients)),
        )

    @cached_property
    def inbound_activity(self):
        return (
            inbound.visible_calls(self.inbound_tickets)
            .select_related("token__connection__system")
            .only(
                "occurred_at",
                "request_ref",
                "scope",
                "operation",
                "outcome",
                "status",
                "ticket_ids",
                "nc_ids",
                "token__connection__system__key",
                "token__connection__system__name",
            )
        )

    def uses(self):
        """An old filter or an individual review may point outside today's scope."""
        # Saved filters lack record IDs. Only show them to readers with access
        # to every possible subject. Agreement actions can span both parties.
        supplier_manager = Exists(agreement_selectors.supplier_managers(self.reader))
        all_agreements = supplier_manager & (
            Q(filters__action__startswith="agreements.supplier_")
            | Exists(agreement_selectors.client_managers(self.reader))
        )
        all_onboarding = Exists(
            onboarding.client_managers(self.reader).filter(unrestricted_regions(self.reader))
        )
        all_stock = Exists(self.supply_stock_leads) & ~Exists(
            SupplyStockCount.objects.exclude(pk__in=self.supply_stock_counts)
        )
        countable_changes = Q(source=Source.CHANGES) & (
            ~Q(filters__has_key="action") | SUPPLY_STOCK_FILTERS
        )
        stock_totals = (
            (countable_changes | Q(source=Source.PEOPLE)) & Exists(SupplyStockCount.objects.all())
        ) | (Q(source=Source.USES) & Exists(WorkspaceUse.objects.filter(SUPPLY_STOCK_FILTERS)))
        records = (
            WorkspaceUse.objects.annotate(
                private_scope=stock_totals
                | Exists(
                    LabModule.objects.filter(
                        key__in=("training", "agreements", "checklists", "continuity", "inventory")
                    )
                )
            )
            .alias(inbound_ticket=KT("filters__ticket"), mail_action=KT("filters__action"))
            .filter(
                ~PICKUP_FILTERS | unrestricted_regions(self.reader),
                ~SUPPLY_STOCK_FILTERS | all_stock,
                ~INVENTORY_FILTERS | Exists(inventory.readers(self.reader)),
                ~ADMIN_FILTERS | self.administrative_scope(),
                ~CONTINUITY_FILTERS | Exists(continuity.managers(self.reader)),
                ~AGREEMENT_FILTERS | all_agreements,
                ~ONBOARDING_FILTERS | all_onboarding,
                ~PERSONNEL_FILTERS
                | (
                    Exists(personnel.admin_scope(self.reader))
                    & (
                        ~Q(filters__action=POSITION_CHANGE)
                        | Exists(LabModule.objects.filter(key="documents", is_enabled=True))
                    )
                ),
                ~MAIL_FILTERS | Q(mail_action__in=self.mail_events.order_by().values("action")),
                ~Q(source=Source.INBOUND, filters__has_key="ticket")
                | Q(inbound_ticket__in=_text_ids(self.inbound_tickets)),
            )
        )
        if not self.enabled:
            return records
        records = records.alias(assistant_person=KT("filters__person")).filter(
            ~Q(source=Source.ASSISTANTS, filters__has_key="person")
            | Q(assistant_person__in=_text_ids(self.assistant_accounts()))
        )
        for key, rows in (
            ("ticket", self.tickets),
            ("organization", self.clients),
            ("access_review", self.reviews),
            ("emergency_use", EmergencyAccess.objects.filter(ticket__in=self.tickets)),
        ):
            records = records.alias(selected=KT(f"filters__{key}")).filter(
                ~Q(filters__has_key=key) | Q(selected__in=_text_ids(rows))
            )
        return records


def records_for(source, scope):
    """Shared by the list, export, markers, saved filter choices and People counts."""
    if source == Source.INBOUND:
        return scope.inbound_activity if scope else InboundActivity.objects.none()
    if source == Source.CHANGES:
        if scope:
            return scope.changes()
        return AuditEvent.objects.filter(
            ~MAIL_EVENTS,
            ~PERSONNEL_EVENTS,
            ~ADMIN_EVENTS,
            ~PICKUP_EVENTS,
            ~SUPPLY_STOCK_EVENTS,
            ~INVENTORY_EVENTS,
            ~CONTINUITY_EVENTS,
            ~AGREEMENT_EVENTS,
            ~ONBOARDING_EVENTS,
            ticket_limits_off(),
            ~Exists(LabModule.objects.filter(key="privacy")),
            actor__is_machine=False,
        ).exclude(object_type=InboundActivity._meta.label_lower)
    if scope is None and source != Source.SIGN_INS:
        records = MODELS[source].objects.filter(
            ticket_limits_off(), ~Exists(LabModule.objects.filter(key="privacy"))
        )
        return (
            records.exclude(
                MAIL_FILTERS
                | PERSONNEL_FILTERS
                | AGREEMENT_FILTERS
                | ONBOARDING_FILTERS
                | CONTINUITY_FILTERS
                | ADMIN_FILTERS
                | PICKUP_FILTERS
                | SUPPLY_STOCK_FILTERS
                | INVENTORY_FILTERS
            )
            if source == Source.USES
            else records
        )
    if source == Source.USES and scope:
        return scope.uses()
    if scope and scope.enabled:
        if source == Source.ACCESS:
            return AccessRecord.objects.filter(ticket_id__in=scope.tickets)
        if source == Source.ASSISTANTS:
            return scope.assistants()
    return MODELS[source].objects.all()


# ------------------------------------------------------------------------------ describing


def describe(source, records, scope):
    """`records` (one page, or an export) as Row objects."""
    records = list(records)
    if source == Source.INBOUND:
        return _inbound_rows(records, scope)
    ids = {getattr(record, ACCOUNT[source]) for record in records}
    if source == Source.ASSISTANTS:
        ids.update(record.actor_id for record in records)
    accounts = _accounts(ids, scope)
    describe_rows = {
        Source.CHANGES: _changes,
        Source.ACCESS: _access,
        Source.SIGN_INS: _sign_ins,
        Source.ASSISTANTS: _assistants,
        Source.USES: _uses,
    }[source]
    rows = []
    for record, cells in zip(records, describe_rows(records, accounts, scope), strict=True):
        for cell, column in zip(cells, COLUMNS[source], strict=True):
            cell.code = column.code
        person, username = _person(accounts, getattr(record, ACCOUNT[source]))
        rows.append(Row(record.occurred_at, person, username, cells))
    return rows


def _accounts(ids, scope):
    # Sign-ins cover every account. The organization named beside an account still
    # follows the same current directory scope as the client filter.
    users = get_user_model().objects.filter(pk__in=ids)
    if scope.enabled:
        return users.prefetch_related(Prefetch("client", queryset=scope.clients)).in_bulk()
    return users.select_related("client").in_bulk()


def _person(accounts, account_id):
    if account_id is None:
        return NOT_RECORDED, ""
    account = accounts.get(account_id)
    if account is None:
        return f"Account {account_id}", "no longer exists"
    return account.get_full_name() or account.get_username(), account.get_username()


def _request_cell(request_ref):
    return Cell(request_ref) if request_ref else Cell(NOT_RECORDED, missing=True)


def _tickets(ids, scope):
    return scope.tickets.filter(pk__in=ids).select_related("client").in_bulk()


def _ticket_cell(ticket, ticket_id):
    if ticket is None:
        return Cell(f"Ticket {ticket_id}", "")
    # A ticket logged for an anonymous caller or an internal problem has no organization.
    return Cell(str(ticket), ticket.client.name if ticket.client_id else "")


ACCESS_REVIEW_TYPE = AccessReview._meta.label_lower
EMERGENCY_TYPE = "desk.emergencyaccess"  # desk.models.EmergencyAccess


def _changes(events, _accounts_read, scope):
    # The ticket each event's object belongs to, read by the object's model.
    by_type = {}
    for event in events:
        by_type.setdefault(event.object_type, set()).add(event.object_id)
    owner = {
        ("desk.servicerequest", pk): int(pk)
        for pk in by_type.get("desk.servicerequest", ())
        if pk.isdigit()
    }
    for object_type, (model, _lookup) in TICKET_PARTS.items():
        ids = [int(pk) for pk in by_type.get(object_type, ()) if pk.isdigit()]
        if not ids:
            continue
        column = TICKET_COLUMNS.get(object_type, "request_id")
        for pk, ticket_id in model.objects.filter(pk__in=ids).values_list("pk", column):
            if ticket_id is not None:
                owner[(object_type, str(pk))] = ticket_id
    tickets = _tickets(set(owner.values()), scope)
    organizations = _organizations(by_type, scope)
    # A review record is named by its number, which never changes.
    review_type = Review._meta.label_lower
    numbers = dict(
        Review.objects.filter(
            pk__in=[int(pk) for pk in by_type.get(review_type, ()) if pk.isdigit()]
        ).values_list("pk", "number")
    )
    # An account changed is named by its username as it stands now.
    user_type = get_user_model()._meta.label_lower
    usernames = {
        str(pk): username
        for pk, username in get_user_model()
        .objects.filter(pk__in=[int(pk) for pk in by_type.get(user_type, ()) if pk.isdigit()])
        .values_list("pk", "username")
    }
    cells = []
    for event in events:
        ticket_id = owner.get((event.object_type, event.object_id))
        if ticket_id is not None:
            record = _ticket_cell(tickets.get(ticket_id), ticket_id)
            if event.object_type == EMERGENCY_TYPE:
                # A use of emergency access is named by its number, which follows from its id.
                number = f"{EMERGENCY_PREFIX}{int(event.object_id):06d}"
                record.text = f"Emergency access {number} on {record.text}"
            elif event.object_type != "desk.servicerequest":
                record.text = f"{_type_label(event.object_type)} on {record.text}"
        elif event.object_type == InboundActivity._meta.label_lower:
            record = Cell("Inbound API call")
        elif event.object_type == ReviewSchedule._meta.label_lower:
            record = Cell("Audit review interval")
        elif event.object_type == review_type and event.object_id.isdigit():
            number = numbers.get(int(event.object_id))
            record = Cell(f"Audit review {number or event.object_id}")
        elif event.object_type == ACCESS_REVIEW_TYPE and event.object_id.isdigit():
            # An access review's number follows from its id (access_reviews.sign_access_review).
            record = Cell(f"Access review {ACCESS_NUMBER_PREFIX}{int(event.object_id):06d}")
        else:
            name = usernames.get(event.object_id) if event.object_type == user_type else None
            record = Cell(
                f"Account {name}"
                if name
                else f"{_type_label(event.object_type)} {event.object_id}",
                organizations.get((event.object_type, event.object_id), ""),
            )
        cells.append([Cell(action_label(event.action)), record, _request_cell(event.request_ref)])
    return cells


def _organizations(by_type, scope):
    """The client organization of each event object that belongs to one and not to a ticket."""
    found = {}
    clients = [int(pk) for pk in by_type.get("clients.client", ()) if pk.isdigit()]
    for client in scope.clients.filter(pk__in=clients):
        found[("clients.client", str(client.pk))] = client.name
    for model, path in (CLIENT_PARTS | PRIVATE_CLIENT_PARTS).items():
        object_type = model._meta.label_lower
        ids = [int(pk) for pk in by_type.get(object_type, ()) if pk.isdigit()]
        if not ids:
            continue
        rows = model.objects.filter(pk__in=ids, **{f"{path}__isnull": False})
        for pk, name in rows.values_list("pk", f"{path}__name"):
            found[(object_type, str(pk))] = name
    return found


def _type_label(object_type):
    try:
        model = apps.get_model(object_type)
    except LookupError, ValueError:
        return object_type
    return str(model._meta.verbose_name).capitalize()


def _access(records, _accounts_read, scope):
    described = opened.describe(records)
    tickets = _tickets({record.ticket_id for record in records}, scope)
    return [
        [
            Cell(row.what, row.detail),
            Cell(row.capacity),
            _ticket_cell(tickets.get(record.ticket_id), record.ticket_id),
            _request_cell(row.request_ref),
        ]
        for record, row in zip(records, described, strict=True)
    ]


# Only public record numbers, including the parent number for an action. Never
# render arbitrary object IDs, descriptions or a model's string representation here.
_QUALITY_NUMBERS = {
    "nonconformance.nonconformance": ("Nonconformance", "number"),
    "nonconformance.correctiveaction": ("Action on", "nonconformance__number"),
    "nonconformance.capa": ("CAPA", "number"),
    "nonconformance.capaaction": ("Action on", "capa__number"),
    "documents.document": ("Document", "number"),
    "internal_audits.audit": ("Internal audit", "number"),
}


def _assistant_records(events, scope):
    by_type = {}
    for event in events:
        if pk := whole_number(event.object_id):
            by_type.setdefault(event.object_type, set()).add(pk)
    found = {}
    for kind, ids in by_type.items():
        if kind == "desk.servicerequest":
            for pk, ticket in _tickets(ids, scope).items():
                found[kind, str(pk)] = _ticket_cell(ticket, pk)
        elif kind == "clients.client":
            for pk, name in scope.clients.filter(pk__in=ids).values_list("pk", "name"):
                found[kind, str(pk)] = Cell("Client organization", name)
        elif kind in _QUALITY_NUMBERS:
            label, field_name = _QUALITY_NUMBERS[kind]
            rows = apps.get_model(kind).objects.filter(pk__in=ids)
            for pk, number in rows.values_list("pk", field_name):
                found[kind, str(pk)] = Cell(f"{label} {number}")
    return found


def _assistants(events, accounts, scope):
    records = _assistant_records(events, scope)
    connections = opened.assistant_connections({event.connection_id for event in events})
    cells = []
    for event in events:
        connection = connections.get((event.connection_id, event.account_id))
        approval = connection[1] if connection else ""
        ended_by = ""
        if event.action == Activity.Action.ENDED:
            ended_by = _person(accounts, event.actor_id)[1] if event.actor_id else "Automatic"
        record = records.get((event.object_type, event.object_id))
        # List calls keep a count without the ticket IDs needed to check today's scope.
        if (
            scope.enabled
            and event.operation in {"search_tickets", "portal_search_tickets"}
            and event.row_count is not None
        ):
            record = Cell("Not shown", missing=True)
        elif event.row_count is not None and record is None:
            record = Cell(
                f"{event.row_count} row" if event.row_count == 1 else f"{event.row_count} rows"
            )
        labels = [item.label for item in Disclosure if item in event.classes]
        cells.append(
            [
                Cell(event.client_name or NOT_RECORDED, approval),
                Cell(event.get_action_display(), event.operation),
                Cell(event.get_outcome_display(), ended_by),
                record or Cell(""),
                Cell(", ".join(labels)),
                _request_cell(event.request_ref),
            ]
        )
    return cells


def _inbound_rows(calls, scope):
    tickets = dict(
        scope.inbound_tickets.filter(
            pk__in={pk for call in calls for pk in call.ticket_ids}
        ).values_list("pk", "number")
    )
    ncs = dict(
        Nonconformance.objects.filter(
            pk__in={pk for call in calls for pk in call.nc_ids}
        ).values_list("pk", "number")
    )
    rows = []
    for call in calls:
        system = call.token.connection.system
        targets = [tickets[pk] for pk in call.ticket_ids] + [ncs[pk] for pk in call.nc_ids]
        request_id = _request_cell(call.request_ref)
        request_id.code = True
        rows.append(
            Row(
                call.occurred_at,
                system.name,
                system.key,
                [
                    Cell(str(call.token_id), code=True),
                    Cell(call.operation, call.get_scope_display()),
                    Cell(call.get_outcome_display(), str(call.status)),
                    Cell(", ".join(targets)),
                    request_id,
                ],
            )
        )
    return rows


def _sign_ins(events, accounts, scope=None):
    cells = []
    for event in events:
        account = accounts.get(event.user_id)
        if account is None:
            # Whether it was a shared demonstration account can no longer be read.
            browser = address = NOT_SHOWN_GONE
        elif account.credentials_locked:
            browser = address = NOT_SHOWN
        else:
            browser = browser_label(event.user_agent) or NOT_RECORDED
            address = signin_history.address_text(event.address) or NOT_RECORDED
        organization = account.client.name if account is not None and account.client else ""
        cells.append(
            [
                Cell(event.get_kind_display(), signin_history.event_details(event)),
                Cell(browser),
                Cell(address),
                Cell(organization),
            ]
        )
    return cells


def _uses(uses, accounts, scope):
    people = _accounts(
        {
            int(use.filters["person"])
            for use in uses
            if str(use.filters.get("person", "")).isdigit()
        },
        scope,
    )
    tickets = _tickets(
        {
            int(use.filters["ticket"])
            for use in uses
            if str(use.filters.get("ticket", "")).isdigit()
        },
        scope,
    )
    clients = scope.clients.in_bulk(
        {
            int(use.filters["organization"])
            for use in uses
            if str(use.filters.get("organization", "")).isdigit()
        }
    )
    calendars = BusinessCalendar.objects.in_bulk(
        {
            int(use.filters[name])
            for use in uses
            for name in ("calendar", "outside_hours")
            if str(use.filters.get(name, "")).isdigit()
        }
    )
    reviews = dict(
        Review.objects.filter(
            pk__in={
                int(use.filters["review"])
                for use in uses
                if str(use.filters.get("review", "")).isdigit()
            }
        ).values_list("pk", "number")
    )
    teams = Team.objects.in_bulk(
        {int(use.filters["team"]) for use in uses if str(use.filters.get("team", "")).isdigit()}
    )
    systems = ExternalSystem.objects.in_bulk(
        {
            int(use.filters["system"])
            for use in uses
            if use.source == Source.INBOUND and str(use.filters.get("system", "")).isdigit()
        }
    )
    cells = []
    for use in uses:
        cells.append(
            [
                Cell(use.get_kind_display(), use.get_source_display()),
                Cell(
                    describe_filters(
                        use, people, tickets, clients, calendars, reviews, teams, systems
                    )
                ),
                Cell("Not shown", missing=True)
                if use.source == Source.INBOUND
                or (
                    use.source in (Source.CHANGES, Source.PEOPLE, Source.USES) and use.private_scope
                )
                or (scope.enabled and use.source not in (Source.SIGN_INS, Source.REVIEWS))
                else Cell(f"{use.rows:,}"),
                _request_cell(use.request_ref),
            ]
        )
    return cells


def describe_filters(
    use, people, tickets, clients, calendars=None, reviews=None, teams=None, systems=None
):
    """The filters a use recorded, in words, with names as they stand now. `calendars` holds the
    business calendars a use names, by id, `reviews` the numbers of the reviews it names and
    `teams` the teams it names."""
    filters = use.filters or {}
    calendars = calendars or {}
    reviews = reviews or {}
    teams = teams or {}
    systems = systems or {}
    if filters.get("invalid"):
        days = filters.get("days")
        shown = ""
        if days:
            shown = "; no period set" if days == "none" else f"; unused after {_days(days)}"
        return f"A filter was not accepted: nothing listed{shown}"

    def calendar_name(value):
        found = calendars.get(int(value)) if str(value).isdigit() else None
        return found.name if found else f"Calendar {value}"

    parts = []
    if person := filters.get("person"):
        account = people.get(int(person)) if str(person).isdigit() else None
        name = _person(people, account.pk)[0] if account else f"Account {person}"
        parts.append(f"Person: {name}")
    if organization := filters.get("organization"):
        client = clients.get(int(organization)) if str(organization).isdigit() else None
        parts.append(f"Organization: {client.name if client else f'Organization {organization}'}")
    if action := filters.get("action"):
        labels = dict(action_choices(use.source)) if use.source != Source.CHANGES else {}
        label = "Scope" if use.source == Source.INBOUND else "Action"
        parts.append(f"{label}: {labels.get(action) or action_label(action)}")
    if outcome := filters.get("outcome"):
        choices = InboundActivity.Outcome if use.source == Source.INBOUND else Activity.Outcome
        parts.append(f"Outcome: {choices(outcome).label}")
    if system := filters.get("system"):
        found = systems.get(int(system)) if str(system).isdigit() else None
        parts.append(f"System: {found.name if found else system}")
    if disclosure := filters.get("disclosure"):
        parts.append(f"Information: {Disclosure(disclosure).label}")
    if ticket := filters.get("ticket"):
        found = tickets.get(int(ticket)) if str(ticket).isdigit() else None
        parts.append(f"Ticket: {found if found else f'Ticket {ticket}'}")
    if calendar := filters.get("outside_hours"):
        parts.append(f"Outside the hours of: {calendar_name(calendar)}")
    if start := filters.get("date_from"):
        parts.append(f"From {start}")
    if end := filters.get("date_to"):
        parts.append(f"To {end}")
    if calendar := filters.get("calendar"):
        name = "not judged" if calendar == "none" else calendar_name(calendar)
        parts.append(f"Business hours: {name}")
    if filters.get("activity") == "outside":
        parts.append("Only activity outside business hours")
    elif filters.get("activity") == "all":
        parts.append("All activity")
    parts.extend(_access_filters(filters, teams))
    if sort := filters.get("sort"):
        if use.source == Source.ACCOUNTS:
            from .access_report import SORTS

            parts.append(f"Sorted by {SORTS.get(sort, sort)}")
        else:
            from .people import sort_label  # people imports this module

            parts.append(f"Sorted by {sort_label(sort)}")
    if review := filters.get("review"):
        number = reviews.get(int(review)) if str(review).isdigit() else None
        parts.append(f"Review {number or review}")
    parts.extend(_access_review_filters(filters))
    parts.extend(_emergency_filters(filters))
    if use.kind == UseKind.VIEWED and filters.get("page") not in (None, "", "1"):
        parts.append(f"Page {filters['page']}")
    return "; ".join(parts) or "No filters"


def _access_filters(filters, teams):
    """The Access review lists' own filters (audit_review.access_forms), in words."""
    from .access_forms import AccountFilter

    choices = {
        name: dict(field.choices)
        for name, field in AccountFilter.base_fields.items()
        if name in ("kind", "status", "role", "capability", "console", "second_factor")
    }
    labels = {
        "kind": "Kind",
        "status": "Status",
        "role": "Role",
        "capability": "Capability",
        "console": "Admin console",
        "second_factor": "Second factor",
    }
    parts = []
    for name, label in labels.items():
        if value := filters.get(name):
            parts.append(f"{label}: {choices[name].get(value) or value}")
    if team := filters.get("team"):
        found = teams.get(int(team)) if str(team).isdigit() else None
        parts.append(f"Team: {found.name if found else f'Team {team}'}")
    if days := filters.get("days"):
        parts.append("No period set" if days == "none" else f"Unused after {_days(days)}")
    return parts


def _access_review_filters(filters):
    """The Access review Reviews tab's uses (audit_review.access_review_views), in words: the form
    that lists the grants to decide on, with the accounts it covered, and an access review shown or
    exported, by its number (AccessReview.number follows from its id)."""
    from .models import ACCESS_NUMBER_PREFIX, AccessScope

    parts = []
    if scope := filters.get("scope"):
        parts.append(f"Accounts: {dict(AccessScope.choices).get(scope, scope)}")
    if filters.get("form") == "new":
        parts.append("Record an access review")
    if review := filters.get("access_review"):
        number = f"{ACCESS_NUMBER_PREFIX}{int(review):06d}" if str(review).isdigit() else review
        parts.append(f"Access review {number}")
    return parts


def _emergency_filters(filters):
    """The Emergency access tab's uses (audit_review.emergency_views), in words: the list's status
    filter, and a use shown, by its number (EmergencyAccess.number follows from its id)."""
    from .emergency import STATUS_LABELS

    parts = []
    if status := filters.get("emergency_status"):
        parts.append(f"Status: {STATUS_LABELS.get(status, status)}")
    if shown := filters.get("emergency_use"):
        number = f"{EMERGENCY_PREFIX}{int(shown):06d}" if str(shown).isdigit() else shown
        parts.append(f"Emergency access {number}")
    return parts


def _days(days):
    return f"{days} day" if str(days) == "1" else f"{days} days"
