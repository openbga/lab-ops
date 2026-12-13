"""Nonconformance and corrective action: an optional module (core.modules key "nonconformance").

A nonconformance (`NC-000123`) records a problem in the laboratory's work: where it came from,
what was done to contain it, whether results already reported were affected and whether the
client was told, its root cause, the actions taken with a person and a due date, and a check
that they worked. Someone other than its owner closes it. Changes go through
nonconformance.services, each audited with the values before and after; reads through
nonconformance.selectors. docs/product.md "Nonconformance and corrective action".
"""

import unicodedata
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone

from attachments.limits import CEILING_BYTES
from attachments.models import ScanStatus

from . import indicator_models  # noqa: F401  (register the indicator models)

NUMBER_PREFIX = "NC-"


class Status(models.TextChoices):
    OPEN = "open", "Open"
    INVESTIGATING = "investigating", "Investigating"
    CORRECTIVE_ACTION = "corrective_action", "Corrective action"
    VERIFICATION = "verification", "Verification"
    CLOSED = "closed", "Closed"


ACTIVE_STATUSES = (
    Status.OPEN,
    Status.INVESTIGATING,
    Status.CORRECTIVE_ACTION,
    Status.VERIFICATION,
)


class Source(models.TextChoices):
    COMPLAINT = "complaint", "Complaint"
    INTERNAL = "internal", "Found internally"
    AUDIT = "audit", "Audit finding"
    PROFICIENCY = "proficiency", "Proficiency testing"
    EQUIPMENT = "equipment", "Equipment"
    EXTERNAL_ASSESSMENT = "external_assessment", "External assessment"
    IMPROVEMENT = "improvement", "Preventive action or improvement"
    OTHER = "other", "Other"


class Severity(models.TextChoices):
    """The laboratory's own grading; its procedures say what each level means."""

    MINOR = "minor", "Minor"
    MAJOR = "major", "Major"
    CRITICAL = "critical", "Critical"


class Impact(models.TextChoices):
    """The decision on results the laboratory has already reported."""

    NONE = "none", "No reported results affected"
    AFFECTED = "affected", "Reported results affected"
    NOT_APPLICABLE = "not_applicable", "Does not concern results"


class ClientNotice(models.TextChoices):
    TOLD = "told", "Client told"
    NOT_NEEDED = "not_needed", "No need to tell a client"


class Effectiveness(models.TextChoices):
    EFFECTIVE = "effective", "Effective"
    NOT_EFFECTIVE = "not_effective", "Not effective"
    NO_ACTION_NEEDED = "no_action_needed", "No corrective action needed"


# Effectiveness results that let a supervisor close the record.
CLOSABLE_RESULTS = frozenset({Effectiveness.EFFECTIVE, Effectiveness.NO_ACTION_NEEDED})


class Nonconformance(models.Model):
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        verbose_name="Performing laboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    number = models.CharField(
        max_length=20,
        blank=True,
        editable=False,
        help_text="NC- and six digits from the record's sequence; means nothing else.",
    )
    title = models.CharField(max_length=160)
    description = models.TextField("what happened", max_length=4000)
    source = models.CharField(max_length=30, choices=Source.choices)
    severity = models.CharField(max_length=20, choices=Severity.choices)
    area = models.CharField(
        "area or section",
        max_length=80,
        blank=True,
        help_text="Where in the laboratory it happened, in the laboratory's own terms.",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="owned_nonconformances",
    )
    # The complaint ticket it was opened from, if any: at most one record per complaint.
    source_request = models.ForeignKey(
        "desk.ServiceRequest",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="nonconformances_opened",
    )
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="raised_nonconformances"
    )
    raised_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    containment = models.TextField(blank=True, max_length=4000)
    root_cause = models.TextField(blank=True, max_length=4000)
    similar_cases = models.TextField(
        "similar cases",
        blank=True,
        max_length=4000,
        help_text="Whether similar nonconformities exist or could occur, and what was checked.",
    )

    impact = models.CharField(max_length=20, choices=Impact.choices, blank=True)
    impact_assessment = models.TextField("orders and reports reviewed", blank=True, max_length=4000)
    impact_recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    impact_recorded_at = models.DateTimeField(null=True, blank=True)
    client_notice = models.CharField(max_length=20, choices=ClientNotice.choices, blank=True)
    notice_evidence = models.ForeignKey(
        "client_notices.Notice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    client_told_on = models.DateField(null=True, blank=True)
    client_told_how = models.CharField(max_length=160, blank=True)
    client_told_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    effectiveness = models.CharField(max_length=20, choices=Effectiveness.choices, blank=True)
    effectiveness_note = models.TextField(blank=True, max_length=4000)
    effectiveness_checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    effectiveness_checked_at = models.DateTimeField(null=True, blank=True)

    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    closure_note = models.TextField(blank=True, max_length=4000)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-raised_at", "-pk"]
        verbose_name = "nonconformance"
        constraints = [
            models.UniqueConstraint(
                fields=["number"], condition=~Q(number=""), name="nonconformance_number_unique"
            ),
            models.UniqueConstraint(
                fields=["source_request"],
                condition=Q(source_request__isnull=False),
                name="nonconformance_one_per_complaint",
                violation_error_message="This complaint already has a nonconformance.",
            ),
            models.CheckConstraint(
                condition=Q(status=Status.CLOSED, closed_at__isnull=False, closed_by__isnull=False)
                | (~Q(status=Status.CLOSED) & Q(closed_at__isnull=True, closed_by__isnull=True)),
                name="nonconformance_closed",
            ),
            models.CheckConstraint(
                condition=Q(closed_by__isnull=True)
                | Q(owner__isnull=False) & ~Q(closed_by=F("owner")),
                name="nonconformance_closed_by_other",
                violation_error_message="Someone other than the owner closes a nonconformance.",
            ),
            models.CheckConstraint(
                condition=Q(effectiveness="", effectiveness_checked_by__isnull=True)
                | (~Q(effectiveness="") & Q(effectiveness_checked_by__isnull=False)),
                name="nonconformance_effectiveness_complete",
            ),
            models.CheckConstraint(
                condition=Q(impact="", impact_recorded_by__isnull=True)
                | (~Q(impact="") & Q(impact_recorded_by__isnull=False)),
                name="nonconformance_impact_complete",
            ),
            models.CheckConstraint(
                condition=~Q(client_notice=ClientNotice.TOLD)
                | Q(client_told_on__isnull=False, client_told_by__isnull=False),
                name="nonconformance_client_told_complete",
            ),
            models.CheckConstraint(
                condition=Q(notice_evidence__isnull=True) | Q(client_notice=ClientNotice.TOLD),
                name="nc_notice_requires_client_told",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "-raised_at"], name="nonconformance_status"),
            models.Index(fields=["owner", "status"], name="nonconformance_owner"),
        ]

    def __str__(self):
        return self.number or f"Nonconformance {self.pk}"

    @property
    def is_closed(self):
        return self.status == Status.CLOSED


class ActionStatus(models.TextChoices):
    OPEN = "open", "Open"
    DONE = "done", "Done"
    CANCELLED = "cancelled", "Cancelled"


class CorrectiveAction(models.Model):
    """One action taken on a nonconformance, with the person who does it and its due date."""

    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="actions"
    )
    description = models.TextField(max_length=2000)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="corrective_actions"
    )
    due_on = models.DateField()
    status = models.CharField(
        max_length=20, choices=ActionStatus.choices, default=ActionStatus.OPEN
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finished_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    finished_at = models.DateTimeField(null=True, blank=True)
    finish_note = models.TextField(blank=True, max_length=2000)

    class Meta:
        ordering = ["due_on", "pk"]
        verbose_name = "corrective action"
        constraints = [
            models.CheckConstraint(
                condition=Q(status=ActionStatus.OPEN, finished_at__isnull=True)
                | (~Q(status=ActionStatus.OPEN) & Q(finished_at__isnull=False)),
                name="corrective_action_finished",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "due_on"], name="corrective_action_due"),
            models.Index(fields=["assignee", "status"], name="corrective_action_assignee"),
        ]

    def __str__(self):
        return f"Action {self.pk} on {self.nonconformance}"


class TicketLink(models.Model):
    """A ticket a nonconformance concerns. Removing one keeps the row with who removed it and
    why."""

    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="ticket_links"
    )
    request = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, related_name="nonconformance_links"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "linked ticket"
        constraints = [
            models.UniqueConstraint(
                fields=["nonconformance", "request"],
                condition=Q(removed_at__isnull=True),
                name="nonconformance_ticket_link_unique",
                violation_error_message="This ticket is already linked.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True)
                | Q(removed_at__isnull=False, removed_by__isnull=False),
                name="nonconformance_ticket_link_removed",
            ),
        ]


class EquipmentLink(models.Model):
    """An equipment reference kept with the nonconformance, including after removal."""

    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="equipment_links"
    )
    asset = models.ForeignKey(
        "equipment.Asset", on_delete=models.PROTECT, related_name="nonconformance_links"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["nonconformance", "asset"],
                condition=Q(removed_at__isnull=True),
                name="nonconformance_equipment_link_once",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(
                    removed_at__isnull=False, removed_by__isnull=False, removal_reason__regex=r"\S"
                ),
                name="nonconformance_equipment_removal_complete",
            ),
        ]


class LinkRole(models.TextChoices):
    """What a linked record in another system is to the nonconformance."""

    INVOLVED = "involved", "Involved"
    REVIEWED = "reviewed", "Reviewed, not affected"
    AFFECTED = "affected", "Reviewed, affected"
    CORRECTED = "corrected", "Corrected or replacement"


class ExternalLink(models.Model):
    """A record in one of the laboratory's other systems (an order, sample, report, lot) that a
    nonconformance concerns: a typed reference shared with tickets (links.ExternalRecordLink),
    never a copy of the record. Person-level records (patient, participant, donor) are refused on
    quality records, also by the database (migration 0003). Removing one keeps the row with who
    removed it and why; nothing else about it changes."""

    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="external_links"
    )
    link = models.ForeignKey(
        "links.ExternalRecordLink", on_delete=models.PROTECT, related_name="nonconformance_links"
    )
    role = models.CharField(max_length=20, choices=LinkRole.choices)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "linked record"
        constraints = [
            models.UniqueConstraint(
                fields=["nonconformance", "link"],
                condition=Q(removed_at__isnull=True),
                name="nonconformance_external_link_once",
                violation_error_message="This record is already linked.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False) & ~Q(removal_reason=""),
                name="nonconformance_external_link_removal_complete",
            ),
        ]

    def __str__(self):
        # Never the identifier or label: they reach admin titles and logs.
        return f"Linked record {self.pk}"


class ExternalOrigin(models.Model):
    """The first reference and the name supplied by the system that opened the record.

    The reference remains in history even if a supervisor later removes it from current links.
    """

    nonconformance = models.OneToOneField(
        Nonconformance, on_delete=models.PROTECT, related_name="external_origin"
    )
    reference = models.OneToOneField(ExternalLink, on_delete=models.PROTECT, related_name="+")
    raised_by_name = models.CharField(max_length=120)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(raised_by_name=""), name="nonconformance_origin_name"
            ),
        ]


class RelationKind(models.TextChoices):
    RELATED = "related", "Related"
    RECURRENCE = "recurrence", "Recurrence"


class Relation(models.Model):
    """A link between two nonconformances, stored once for the pair: `earlier` is the one with the
    lower number. Related, or a recurrence: the later record is the same problem happening again.
    At most one current link per pair; removing one keeps the row with who removed it and why."""

    earlier = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="later_relations"
    )
    later = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="earlier_relations"
    )
    kind = models.CharField(max_length=20, choices=RelationKind.choices)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "related nonconformance"
        constraints = [
            models.CheckConstraint(
                condition=Q(earlier__lt=F("later")), name="nonconformance_relation_ordered"
            ),
            models.UniqueConstraint(
                fields=["earlier", "later"],
                condition=Q(removed_at__isnull=True),
                name="nonconformance_relation_once",
                violation_error_message="These nonconformances are already linked.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False) & ~Q(removal_reason=""),
                name="nonconformance_relation_removal_complete",
            ),
        ]
        indexes = [models.Index(fields=["later", "removed_at"], name="nc_relation_later")]

    def __str__(self):
        return f"Relation {self.pk}"


class RecordFile(models.Model):
    """A file kept on a nonconformance: a photo, a printout, a log or a report that shows what
    happened or what was done. Added by the owner or a supervisor while the record is open, with a
    short description; inspected from its bytes and given a checksum as a ticket's files are
    (attachments.inspection). Never changed or deleted: a supervisor may withdraw it once, with a
    reason (migration 0002's trigger allows only that). The bytes are in RecordFileBlob, a separate
    table read for scans and authorized downloads."""

    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="files"
    )
    description = models.CharField(max_length=200)
    # Shown to readers of the record; never used for storage or the download name.
    original_name = models.CharField(max_length=200)
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    # Historical value at upload. Use attachments.scanning for current availability.
    scan_status = models.CharField(
        max_length=20, choices=ScanStatus.choices, default=ScanStatus.NOT_SCANNED
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "nonconformance file"
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES), name="nonconformance_file_size"
            ),
            models.CheckConstraint(
                condition=Q(
                    withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawal_reason=""
                )
                | Q(withdrawn_at__isnull=False, withdrawn_by__isnull=False)
                & ~Q(withdrawal_reason=""),
                name="nonconformance_file_withdrawal_complete",
            ),
        ]

    def __str__(self):
        # Never the file name or description: they reach admin titles and logs.
        return f"File {self.pk}"

    @property
    def is_withdrawn(self):
        return self.withdrawn_at is not None

    @property
    def download_name(self):
        """A generated name from the record's number and the file's id, never the file's own
        name: "NC-000123-file-7.pdf"."""
        return f"{self.nonconformance.number or 'nonconformance'}-file-{self.pk}.{self.extension}"


class RecordFileBlob(models.Model):
    file = models.OneToOneField(
        RecordFile, primary_key=True, on_delete=models.PROTECT, related_name="blob"
    )
    data = models.BinaryField()

    def __str__(self):
        return f"Bytes of nonconformance file {self.file_id}"


class FileDownload(models.Model):
    """One download of a nonconformance's file (views.file_download): who, when, which file and
    the request ID; never what the file holds. Supervisors read them on the record's Who downloaded
    its files page.

    History: the database refuses to change or delete a row (migration 0002); reset_demo empties
    the table with TRUNCATE, which row triggers do not see. Written with the answer it is about
    (core.access.keep), so a download that is not sent leaves none, and one whose record cannot be
    written is not sent."""

    id = models.BigAutoField(primary_key=True)
    # By the database's clock, when the record is written, just after the file was read.
    occurred_at = models.DateTimeField(db_default=Now())
    # The account, by id, as for access records (core.models.AccessRecord): a record outlives its
    # account, and writing one waits for nothing on the account's row.
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,
        related_name="+",
    )
    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, db_index=False, related_name="+"
    )
    file = models.ForeignKey(RecordFile, on_delete=models.PROTECT, related_name="downloads")
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by views.file_download: no model permission to grant, and no admin.
        default_permissions = ()
        indexes = [
            models.Index(fields=["nonconformance", "-id"], name="nc_file_download_record"),
        ]

    def __str__(self):
        return f"Download {self.pk} of file {self.file_id}"


# ------------------------------------------------------------------------------ CAPA
#
# Corrective and preventive action (docs/product.md "Corrective and preventive action"): a record
# of its own (`CAPA-000123`, roadmap open decision 10), linked to the nonconformances it answers,
# or to none when it prevents a problem that has not happened. Its plan of actions is approved by
# a supervisor with a sign-off before the actions open; a change to an approved plan waits for a
# new approval, and every approved revision is kept (PlanApproval and its core.models.SignOff).
# Changes go through nonconformance.capa_services; reads through nonconformance.capa_selectors.

CAPA_PREFIX = "CAPA-"
# A text that holds something other than whitespace, by Python's str.isspace (what the services'
# trimming removes), for the database's checks: PostgreSQL's own classes depend on its locale.
NOT_BLANK = "[^\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"


class CapaStatus(models.TextChoices):
    OPEN = "open", "Open"
    INVESTIGATING = "investigating", "Investigating"
    PLAN_APPROVAL = "plan_approval", "Plan approval"
    IMPLEMENTING = "implementing", "Implementing"
    EFFECTIVENESS_CHECK = "effectiveness_check", "Effectiveness check"
    CLOSED = "closed", "Closed"


CAPA_ACTIVE_STATUSES = (
    CapaStatus.OPEN,
    CapaStatus.INVESTIGATING,
    CapaStatus.PLAN_APPROVAL,
    CapaStatus.IMPLEMENTING,
    CapaStatus.EFFECTIVENESS_CHECK,
)
# Statuses in which the plan's actions may be added, changed or removed.
PLAN_EDITABLE_STATUSES = (CapaStatus.OPEN, CapaStatus.INVESTIGATING, CapaStatus.IMPLEMENTING)


class CapaOrigin(models.TextChoices):
    """What the CAPA was opened for. Nonconformances it answers are linked (CapaLink) whatever the
    origin."""

    NONCONFORMANCE = "nonconformance", "Nonconformance"
    COMPLAINT = "complaint", "Complaint"
    # Opened from a finding of an internal audit (internal_audits.services.open_capa), which keeps
    # the link to the finding.
    AUDIT = "audit", "Audit finding"
    TREND = "trend", "Trend"
    PREVENTIVE = "preventive", "Preventive: a problem that has not happened"
    OTHER = "other", "Other"


class CapaEffectiveness(models.TextChoices):
    EFFECTIVE = "effective", "Effective"
    NOT_EFFECTIVE = "not_effective", "Not effective"


class Capa(models.Model):
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        verbose_name="Performing laboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    number = models.CharField(
        max_length=20,
        blank=True,
        editable=False,
        help_text="CAPA- and six digits from the record's sequence; means nothing else.",
    )
    title = models.CharField(max_length=160)
    problem = models.TextField("problem statement", max_length=4000)
    origin = models.CharField(max_length=20, choices=CapaOrigin.choices)
    status = models.CharField(max_length=30, choices=CapaStatus.choices, default=CapaStatus.OPEN)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="owned_capas",
    )
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="raised_capas"
    )
    raised_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    extent = models.TextField(
        blank=True,
        max_length=4000,
        help_text="Which other results, sites, clients or periods may be affected, and what was "
        "checked.",
    )
    # The level on the laboratory's own scale (CapaSettings.risk_levels) as chosen when recorded,
    # kept as written: a later change to the scale does not change it.
    risk_level = models.CharField(max_length=80, blank=True)
    risk_reasoning = models.TextField(blank=True, max_length=4000)
    root_cause = models.TextField(blank=True, max_length=4000)
    # The method from the laboratory's list (CapaSettings.root_cause_methods), kept as written.
    root_cause_method = models.CharField(max_length=80, blank=True)

    # The plan: whether it holds changes no approval covers yet, and the number of the last
    # approved revision (0 before the first approval).
    plan_changed = models.BooleanField(default=False)
    approved_revision = models.PositiveIntegerField(default=0)
    # The effectiveness check the plan plans, approved with it: what will be checked (the records,
    # results or measures, and what will show the actions worked) and the first day it can be done
    # (a laboratory date). Both or neither: a plan approved before checks were planned has
    # neither. A change to them is a change to the plan.
    # A database default too, so an instance of the release before still saving CAPAs while both
    # run during an upgrade (or after a code rollback) writes a CAPA without a planned check.
    check_plan = models.TextField(
        "what will be checked", blank=True, default="", db_default="", max_length=2000
    )
    check_from = models.DateField("check can be done from", null=True, blank=True)

    effectiveness = models.CharField(max_length=20, choices=CapaEffectiveness.choices, blank=True)
    effectiveness_note = models.TextField(blank=True, max_length=4000)
    effectiveness_checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    effectiveness_checked_at = models.DateTimeField(null=True, blank=True)

    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    closure_note = models.TextField(blank=True, max_length=4000)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-raised_at", "-pk"]
        verbose_name = "CAPA"
        verbose_name_plural = "CAPAs"
        constraints = [
            models.UniqueConstraint(
                fields=["number"], condition=~Q(number=""), name="capa_number_unique"
            ),
            models.CheckConstraint(
                condition=Q(
                    status=CapaStatus.CLOSED, closed_at__isnull=False, closed_by__isnull=False
                )
                & Q(closure_note__regex=NOT_BLANK)
                | ~Q(status=CapaStatus.CLOSED)
                & Q(closed_at__isnull=True, closed_by__isnull=True, closure_note=""),
                name="capa_closed",
            ),
            models.CheckConstraint(
                condition=Q(closed_by__isnull=True)
                | Q(owner__isnull=False) & ~Q(closed_by=F("owner")),
                name="capa_closed_by_other",
                violation_error_message="Someone other than the owner closes a CAPA.",
            ),
            models.CheckConstraint(
                condition=Q(
                    effectiveness="",
                    effectiveness_note="",
                    effectiveness_checked_by__isnull=True,
                    effectiveness_checked_at__isnull=True,
                )
                | ~Q(effectiveness="")
                & Q(effectiveness_note__regex=NOT_BLANK)
                & Q(effectiveness_checked_by__isnull=False, effectiveness_checked_at__isnull=False),
                name="capa_effectiveness_complete",
            ),
            models.CheckConstraint(
                condition=Q(check_plan="", check_from__isnull=True)
                | Q(check_plan__regex=NOT_BLANK, check_from__isnull=False),
                name="capa_check_planned_complete",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "-raised_at"], name="capa_status"),
            models.Index(fields=["owner", "status"], name="capa_owner"),
        ]

    def __str__(self):
        return self.number or f"CAPA {self.pk}"

    @property
    def is_closed(self):
        return self.status == CapaStatus.CLOSED


class CapaActionKind(models.TextChoices):
    CORRECTION = "correction", "Correction"
    CORRECTIVE = "corrective", "Corrective action"
    PREVENTIVE = "preventive", "Preventive action"


class CapaActionState(models.TextChoices):
    """Planned: in the plan, waiting for an approval of its current wording. Open: approved, to be
    done. Done: marked done with what was done, waiting for someone else to verify it. Verified:
    someone other than its person and whoever marked it done recorded that it was done; "not
    verified" returns it to Open with the reason. Removed: taken out of the plan, kept with who
    removed it and why."""

    PLANNED = "planned", "Waiting for approval"
    OPEN = "open", "Open"
    DONE = "done", "Done, to verify"
    VERIFIED = "verified", "Verified"
    REMOVED = "removed", "Removed"


# Actions marked done, verified or not yet: they hold what was done.
FINISHED_STATES = ("done", "verified")


class CapaAction(models.Model):
    """One action of a CAPA's plan: a correction, a corrective action or a preventive action, with
    the person who does it, a due date and what will show it is done."""

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="actions")
    kind = models.CharField(max_length=20, choices=CapaActionKind.choices)
    description = models.TextField(max_length=2000)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="capa_actions"
    )
    due_on = models.DateField()
    done_when = models.TextField("what will show it is done", max_length=1000)
    state = models.CharField(
        max_length=20, choices=CapaActionState.choices, default=CapaActionState.PLANNED
    )
    # The plan revision whose approval covers the action as it now reads (None until approved, and
    # again after a change).
    approved_in = models.PositiveIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finished_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    finished_at = models.DateTimeField(null=True, blank=True)
    finish_note = models.TextField(blank=True, max_length=2000)
    # Who verified it was done, when, and what they checked (optional): never its own person or
    # whoever marked it done.
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verification_note = models.TextField(blank=True, max_length=2000)
    # The last time it was found not verified and returned to Open: by whom, why, and what was
    # done as it was marked then (each earlier return is in its history).
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    returned_at = models.DateTimeField(null=True, blank=True)
    return_reason = models.TextField(blank=True, max_length=2000)
    returned_finish_note = models.TextField(blank=True, max_length=2000)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)
    # For a removed action: the last approved revision when it was removed (0 before any), so the
    # next approval lists the removals it covers.
    removed_after = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["due_on", "pk"]
        verbose_name = "CAPA action"
        constraints = [
            models.CheckConstraint(
                condition=Q(state__in=FINISHED_STATES, finished_at__isnull=False)
                & Q(finished_by__isnull=False)
                & Q(finish_note__regex=NOT_BLANK)
                | ~Q(state__in=FINISHED_STATES)
                & Q(finished_at__isnull=True, finished_by__isnull=True, finish_note=""),
                name="capa_action_finished_complete",
            ),
            models.CheckConstraint(
                condition=Q(state=CapaActionState.VERIFIED, verified_at__isnull=False)
                & Q(verified_by__isnull=False)
                & ~Q(verified_by=F("owner"))
                & ~Q(verified_by=F("finished_by"))
                | ~Q(state=CapaActionState.VERIFIED)
                & Q(verified_at__isnull=True, verified_by__isnull=True, verification_note=""),
                name="capa_action_verified_complete",
                violation_error_message="Someone other than the action's person and whoever "
                "marked it done verifies it.",
            ),
            models.CheckConstraint(
                condition=Q(returned_at__isnull=True, returned_by__isnull=True, return_reason="")
                & Q(returned_finish_note="")
                | Q(returned_at__isnull=False, returned_by__isnull=False)
                & Q(return_reason__regex=NOT_BLANK, returned_finish_note__regex=NOT_BLANK),
                name="capa_action_return_complete",
            ),
            models.CheckConstraint(
                condition=Q(state=CapaActionState.REMOVED, removed_at__isnull=False)
                & Q(removed_by__isnull=False, removed_after__isnull=False)
                & Q(removal_reason__regex=NOT_BLANK)
                | ~Q(state=CapaActionState.REMOVED)
                & Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                & Q(removed_after__isnull=True),
                name="capa_action_removal_complete",
            ),
            models.CheckConstraint(
                condition=Q(state=CapaActionState.PLANNED, approved_in__isnull=True)
                | Q(state=CapaActionState.REMOVED)
                | Q(state__in=[CapaActionState.OPEN, *FINISHED_STATES])
                & Q(approved_in__isnull=False),
                name="capa_action_approved",
            ),
        ]
        indexes = [
            models.Index(fields=["state", "due_on"], name="capa_action_due"),
            models.Index(fields=["owner", "state"], name="capa_action_owner"),
        ]

    def __str__(self):
        return f"Action {self.pk} on {self.capa}"


class ExtensionState(models.TextChoices):
    ASKED = "asked", "Waiting for a decision"
    GRANTED = "granted", "Granted"
    REFUSED = "refused", "Refused"
    # The action stopped being open before anyone decided (marked done, changed or removed).
    LAPSED = "lapsed", "Lapsed"


class CapaActionExtension(models.Model):
    """More time for an open action of an approved plan: asked for with a reason and a new due
    date by its person, the CAPA's owner or a supervisor, then granted or refused by a supervisor
    other than whoever asked. Granting moves the action's due date; the date before it is kept
    here, so the first due date and every extension stay on the record. One request waits at a
    time. Never deleted, and only its decision is ever written (migration 0005)."""

    action = models.ForeignKey(CapaAction, on_delete=models.PROTECT, related_name="extensions")
    due_on_before = models.DateField("due date when asked")
    new_due_on = models.DateField("new due date")
    reason = models.TextField(max_length=4000)
    asked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    asked_at = models.DateTimeField(auto_now_add=True)
    state = models.CharField(
        max_length=20, choices=ExtensionState.choices, default=ExtensionState.ASKED
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, max_length=2000)

    class Meta:
        ordering = ["asked_at", "pk"]
        verbose_name = "CAPA action extension"
        constraints = [
            models.UniqueConstraint(
                fields=["action"],
                condition=Q(state=ExtensionState.ASKED),
                name="capa_extension_one_waiting",
                violation_error_message="An extension of this action is already waiting.",
            ),
            models.CheckConstraint(
                condition=Q(new_due_on__gt=F("due_on_before")), name="capa_extension_later"
            ),
            models.CheckConstraint(
                condition=Q(reason__regex=NOT_BLANK), name="capa_extension_reason"
            ),
            models.CheckConstraint(
                condition=Q(state=ExtensionState.ASKED)
                & Q(decided_by__isnull=True, decided_at__isnull=True, decision_note="")
                | Q(state__in=[ExtensionState.GRANTED, ExtensionState.LAPSED])
                & Q(decided_by__isnull=False, decided_at__isnull=False)
                | Q(state=ExtensionState.REFUSED)
                & Q(decided_by__isnull=False, decided_at__isnull=False)
                & Q(decision_note__regex=NOT_BLANK),
                name="capa_extension_decided_complete",
            ),
            models.CheckConstraint(
                condition=~Q(state__in=[ExtensionState.GRANTED, ExtensionState.REFUSED])
                | ~Q(decided_by=F("asked_by")),
                name="capa_extension_decided_by_other",
                violation_error_message="A supervisor other than whoever asked decides.",
            ),
        ]
        indexes = [models.Index(fields=["state", "action"], name="capa_extension_state")]

    def __str__(self):
        return f"Extension {self.pk} of action {self.action_id}"


class CapaCheck(models.Model):
    """One effectiveness check recorded on a CAPA: its number (1, 2, ... in the order recorded),
    the approved plan revision it checked, the check that revision planned as it stood then (what
    and from which day; blank for a plan approved before checks were planned), the result, what
    was checked and what it showed, by whom and when. Not effective returns the CAPA to
    Implementing for a new revision of its plan; the CAPA's own effectiveness columns hold only
    the check of the current round, which a closing signs. Never changed or deleted (migration
    0008), so every check stays on the record. A check written to those columns without its row
    (by an instance of the release before, while both run during an upgrade) is added here by the
    database (migration 0008's capa_check_kept trigger)."""

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="checks")
    number = models.PositiveIntegerField()
    plan_revision = models.PositiveIntegerField()
    planned = models.TextField(blank=True, max_length=2000)
    planned_from = models.DateField(null=True, blank=True)
    result = models.CharField(max_length=20, choices=CapaEffectiveness.choices)
    note = models.TextField(max_length=4000)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    checked_at = models.DateTimeField()

    class Meta:
        ordering = ["number"]
        default_permissions = ()
        verbose_name = "CAPA effectiveness check"
        constraints = [
            models.UniqueConstraint(fields=["capa", "number"], name="capa_check_once"),
            models.CheckConstraint(condition=Q(number__gte=1), name="capa_check_number"),
            models.CheckConstraint(
                condition=Q(result__in=CapaEffectiveness.values), name="capa_check_result"
            ),
            models.CheckConstraint(condition=Q(note__regex=NOT_BLANK), name="capa_check_note"),
            models.CheckConstraint(
                condition=Q(planned="", planned_from__isnull=True)
                | Q(planned__regex=NOT_BLANK, planned_from__isnull=False),
                name="capa_check_row_planned_complete",
            ),
        ]

    def __str__(self):
        return f"Check {self.number} of {self.capa_id}"


# ------------------------------------------------------------------------------ evidence
#
# What shows that an action was done: files (a scan of a signed training sheet, a photo of a new
# label, a revised form) and records in the laboratory's other systems (a change request, a
# training record, a revised procedure's number), added to an open action, or one waiting for
# verification, by its person, the CAPA's owner or a supervisor, so whoever verifies it reads them.
# Kept as nonconformance files and linked records are: a file never changes and is withdrawn by a
# supervisor with a reason, a linked record is removed with a reason, and every download is
# recorded (migration 0007).


class CapaEvidenceFile(models.Model):
    """A file kept on a CAPA action as evidence that it was done. Inspected from its bytes and
    given a checksum as a nonconformance's files are (RecordFile); never changed or deleted: a
    supervisor may withdraw it once, with a reason (migration 0007's trigger allows only that).
    Its bytes are in CapaEvidenceFileBlob, read for scans and authorized downloads."""

    action = models.ForeignKey(CapaAction, on_delete=models.PROTECT, related_name="evidence_files")
    description = models.CharField(max_length=200)
    # Shown to readers of the CAPA; never used for storage or the download name.
    original_name = models.CharField(max_length=200)
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    # Historical value at upload. Use attachments.scanning for current availability.
    scan_status = models.CharField(
        max_length=20, choices=ScanStatus.choices, default=ScanStatus.NOT_SCANNED
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "CAPA evidence file"
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES), name="capa_evidence_file_size"
            ),
            models.CheckConstraint(
                condition=Q(
                    withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawal_reason=""
                )
                | Q(withdrawn_at__isnull=False, withdrawn_by__isnull=False)
                & Q(withdrawal_reason__regex=NOT_BLANK),
                name="capa_evidence_file_withdrawal_complete",
            ),
        ]

    def __str__(self):
        # Never the file name or description: they reach admin titles and logs.
        return f"Evidence file {self.pk}"

    @property
    def is_withdrawn(self):
        return self.withdrawn_at is not None

    @property
    def download_name(self):
        """A generated name from the CAPA's number and the file's id, never the file's own name:
        "CAPA-000123-evidence-7.pdf"."""
        number = self.action.capa.number or "capa"
        return f"{number}-evidence-{self.pk}.{self.extension}"


class CapaEvidenceFileBlob(models.Model):
    file = models.OneToOneField(
        CapaEvidenceFile, primary_key=True, on_delete=models.PROTECT, related_name="blob"
    )
    data = models.BinaryField()

    def __str__(self):
        return f"Bytes of evidence file {self.file_id}"


class CapaEvidenceDownload(models.Model):
    """One download of a CAPA action's evidence file (capa_views.evidence_download): who, when,
    which file and the request ID; never what the file holds. Supervisors read them on the CAPA's
    Who downloaded its evidence page. As FileDownload: the database refuses to change or delete a
    row (migration 0007), and it is written with the answer it is about (core.access.keep)."""

    id = models.BigAutoField(primary_key=True)
    occurred_at = models.DateTimeField(db_default=Now())
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,
        related_name="+",
    )
    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, db_index=False, related_name="+")
    file = models.ForeignKey(CapaEvidenceFile, on_delete=models.PROTECT, related_name="downloads")
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by capa_views.evidence_download: no model permission to grant, and no admin.
        default_permissions = ()
        indexes = [models.Index(fields=["capa", "-id"], name="capa_evidence_download")]

    def __str__(self):
        return f"Download {self.pk} of evidence file {self.file_id}"


class CapaEvidenceLink(models.Model):
    """A record in one of the laboratory's other systems that shows a CAPA action was done (a
    change request, a training record, a revised procedure): a typed reference shared with tickets
    and nonconformances (links.ExternalRecordLink), never a copy of the record and never a
    person-level record, which the service and the database refuse (migration 0007). Removing one
    keeps the row with who removed it and why."""

    action = models.ForeignKey(CapaAction, on_delete=models.PROTECT, related_name="evidence_links")
    link = models.ForeignKey(
        "links.ExternalRecordLink", on_delete=models.PROTECT, related_name="capa_evidence"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "CAPA evidence record"
        constraints = [
            models.UniqueConstraint(
                fields=["action", "link"],
                condition=Q(removed_at__isnull=True),
                name="capa_evidence_link_once",
                violation_error_message="This record is already linked to this action.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False)
                & Q(removal_reason__regex=NOT_BLANK),
                name="capa_evidence_link_removal_complete",
            ),
        ]
        indexes = [models.Index(fields=["link", "added_at"], name="capa_evidence_link")]

    def __str__(self):
        # Never the identifier or label: they reach admin titles and logs.
        return f"Evidence record {self.pk}"


class CapaLink(models.Model):
    """A nonconformance a CAPA answers. Removing one keeps the row with who removed it and why
    (migration 0004's trigger allows only that)."""

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="nonconformance_links")
    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="capa_links"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "nonconformance of a CAPA"
        constraints = [
            models.UniqueConstraint(
                fields=["capa", "nonconformance"],
                condition=Q(removed_at__isnull=True),
                name="capa_link_once",
                violation_error_message="This nonconformance is already linked to this CAPA.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False)
                & Q(removal_reason__regex=NOT_BLANK),
                name="capa_link_removal_complete",
            ),
        ]
        indexes = [models.Index(fields=["nonconformance", "removed_at"], name="capa_link_nc")]

    def __str__(self):
        return f"CAPA link {self.pk}"


class CapaDecision(models.TextChoices):
    NEEDED = "needed", "CAPA needed"
    NOT_NEEDED = "not_needed", "No CAPA needed"


class NonconformanceCapaDecision(models.Model):
    """A nonconformance's decision on whether a CAPA is needed, recorded before it closes: needed
    (the CAPAs are its current CapaLink rows) or not needed, with the reason. One row per record,
    changed in place; each change is in the record's history. Its own table, so that the
    nonconformance's table is unchanged by the CAPA migration."""

    nonconformance = models.OneToOneField(
        Nonconformance, on_delete=models.PROTECT, primary_key=True, related_name="capa_decision"
    )
    decision = models.CharField(max_length=20, choices=CapaDecision.choices, blank=True)
    note = models.TextField(blank=True, max_length=2000)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "CAPA decision"
        constraints = [
            models.CheckConstraint(
                condition=Q(decision="", decided_by__isnull=True, decided_at__isnull=True, note="")
                | Q(decision=CapaDecision.NEEDED, decided_by__isnull=False)
                & Q(decided_at__isnull=False)
                | Q(decision=CapaDecision.NOT_NEEDED, decided_by__isnull=False)
                & Q(decided_at__isnull=False)
                & Q(note__regex=NOT_BLANK),
                name="nonconformance_capa_decision_complete",
            ),
        ]

    def __str__(self):
        return f"CAPA decision of nonconformance {self.nonconformance_id}"


class CapaDecisionSignature(models.Model):
    """An action verification or rejection, or a rejected plan (no action).

    Revision is the CAPA revision before signing. A rejected plan consumes no approval
    number. Every decision survives a return, rework and resubmission.
    """

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="signed_decisions")
    action = models.ForeignKey(CapaAction, on_delete=models.PROTECT, null=True)
    revision = models.PositiveBigIntegerField()
    sign_off = models.OneToOneField("core.SignOff", on_delete=models.PROTECT)

    class Meta:
        default_permissions = ()
        ordering = ["-revision"]
        constraints = [
            models.UniqueConstraint(fields=["capa", "revision"], name="capa_decision_signed_once"),
        ]


class PlanApproval(models.Model):
    """One approved revision of a CAPA's plan: its number (1, 2, ...) and the sign-off that
    approved it (core.models.SignOff, by id: what was signed, by whom, when and its checksum are
    there). Never changed or deleted (migration 0004)."""

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="plan_approvals")
    number = models.PositiveIntegerField()
    sign_off_id = models.BigIntegerField(unique=True)

    class Meta:
        ordering = ["number"]
        default_permissions = ()
        verbose_name = "approved plan revision"
        constraints = [
            models.UniqueConstraint(fields=["capa", "number"], name="capa_plan_approval_once"),
            models.CheckConstraint(condition=Q(number__gte=1), name="capa_plan_approval_number"),
        ]

    def __str__(self):
        return f"Revision {self.number} of {self.capa_id}"


# ------------------------------------------------------------------------------ signed closings
#
# Closing a CAPA or a nonconformance is a sign-off (core.models.SignOff, meaning Approved) by the
# supervisor who closes it, over what its closing page showed: the record as closed, with its
# actions, their verification and its effectiveness check (capa_services.closing_facts,
# services.closing_facts) and the closing note. Each closing is kept; reopening clears the
# record's closing columns and keeps its closings here.


class CapaClosing(models.Model):
    """One signed closing of a CAPA: its number (1, 2, ... for each time it closed) and the
    sign-off that closed it (core.models.SignOff, by id). Never changed or deleted (migration
    0006); a CAPA reopened later keeps it."""

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="closings")
    number = models.PositiveIntegerField()
    sign_off_id = models.BigIntegerField(unique=True)

    class Meta:
        ordering = ["number"]
        default_permissions = ()
        verbose_name = "signed CAPA closing"
        constraints = [
            models.UniqueConstraint(fields=["capa", "number"], name="capa_closing_once"),
            models.CheckConstraint(condition=Q(number__gte=1), name="capa_closing_number"),
        ]

    def __str__(self):
        return f"Closing {self.number} of {self.capa_id}"


class NonconformanceClosing(models.Model):
    """One signed closing of a nonconformance, as CapaClosing is of a CAPA."""

    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="closings"
    )
    number = models.PositiveIntegerField()
    sign_off_id = models.BigIntegerField(unique=True)

    class Meta:
        ordering = ["number"]
        default_permissions = ()
        verbose_name = "signed nonconformance closing"
        constraints = [
            models.UniqueConstraint(
                fields=["nonconformance", "number"], name="nonconformance_closing_once"
            ),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="nonconformance_closing_number"
            ),
        ]

    def __str__(self):
        return f"Closing {self.number} of {self.nonconformance_id}"


# The days a recurrence watch may last (CapaSettings.recurrence_watch_days).
WATCH_LIMITS = (1, 730)


class CapaSettings(models.Model):
    """The laboratory's own lists for CAPAs, kept by supervisors: its risk levels, lowest first,
    and its root-cause methods; and the days a closed CAPA is watched for a recurrence (empty: no
    watch). The product ships none of them (roadmap open decision 4). One row (pk 1), created when
    first saved."""

    risk_levels = models.JSONField(default=list, blank=True)
    root_cause_methods = models.JSONField(default=list, blank=True)
    recurrence_watch_days = models.PositiveSmallIntegerField(
        "recurrence watch in days", null=True, blank=True
    )
    revision = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "CAPA settings"
        verbose_name_plural = "CAPA settings"
        constraints = [
            models.CheckConstraint(condition=Q(pk=1), name="capa_settings_single"),
            models.CheckConstraint(
                condition=Q(recurrence_watch_days__isnull=True)
                | Q(
                    recurrence_watch_days__gte=WATCH_LIMITS[0],
                    recurrence_watch_days__lte=WATCH_LIMITS[1],
                ),
                name="capa_settings_watch_days",
            ),
        ]

    def __str__(self):
        return "CAPA settings"


# ------------------------------------------------------------------------------ trends
#
# A rule counts nonconformances (together, by area, source or both) or tickets or complaints
# (by category or client organization) over the last `period_days` laboratory days including today.
# A group whose count reaches the threshold is a trend reached (Trend,
# `TRD-000123`): it keeps the rule as it stood, the group, the first day counted and the records
# counted (TrendCount), and waits for a supervisor's CAPA decision. Each record is counted
# by each rule at most once, so the next trend of a rule needs new records. What a rule counts
# (its sources and grouping) is fixed when it is written; its name, period and threshold change
# with a reason, and it is retired with a reason, never deleted. nonconformance.trends.

TREND_PREFIX = "TRD-"


def compared(text):
    """Text as two areas, or two rule names, are compared: Unicode compatibility form (NFKC),
    spaces collapsed and case folded, so "Cold  room" and "COLD ROOM", or "Straße" and "STRASSE",
    are the same."""
    return " ".join(unicodedata.normalize("NFKC", text or "").split()).casefold()


class TicketKind(models.TextChoices):
    TICKET = "ticket", "Tickets"
    COMPLAINT = "complaint", "Complaints only"


class TrendGrouping(models.TextChoices):
    AREA = "area", "By area"
    SOURCE = "source", "By source"
    AREA_SOURCE = "area_source", "By area and source"
    ALL = "all", "All together"
    CATEGORY = "category", "By category"
    CLIENT = "client", "By client organization"


TICKET_GROUPINGS = (TrendGrouping.CATEGORY, TrendGrouping.CLIENT)
NC_GROUPINGS = [value for value in TrendGrouping.values if value not in TICKET_GROUPINGS]


# Groupings that need an area: a record with no area is not counted by them.
AREA_GROUPINGS = (TrendGrouping.AREA, TrendGrouping.AREA_SOURCE)
SOURCE_GROUPINGS = (TrendGrouping.SOURCE, TrendGrouping.AREA_SOURCE)
PERIOD_LIMITS = (1, 365)
THRESHOLD_LIMITS = (2, 999)


class TrendRule(models.Model):
    name = models.CharField(max_length=120)
    # Ticket rules keep their chosen category ids and labels as written. All other
    # rules count nonconformances from the named sources (empty means every source).
    ticket_kind = models.CharField(
        max_length=10, choices=TicketKind.choices, blank=True, default="", db_default=""
    )
    categories = models.JSONField(default=list, db_default=[], blank=True)
    sources = models.JSONField(default=list, blank=True)
    grouping = models.CharField(max_length=20, choices=TrendGrouping.choices)
    period_days = models.PositiveSmallIntegerField("period in days")
    threshold = models.PositiveSmallIntegerField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # When the services last wrote, changed or retired it: a scheduled count that began before
    # leaves it to the next run (nonconformance.trends.count_trends). Empty for a row written
    # otherwise.
    changed_at = models.DateTimeField(null=True, blank=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    retired_at = models.DateTimeField(null=True, blank=True)
    retire_reason = models.TextField(blank=True, max_length=2000)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        default_permissions = ()
        verbose_name = "trend rule"
        constraints = [
            models.CheckConstraint(
                condition=Q(period_days__gte=PERIOD_LIMITS[0], period_days__lte=PERIOD_LIMITS[1]),
                name="trend_rule_period",
            ),
            models.CheckConstraint(
                condition=Q(threshold__gte=THRESHOLD_LIMITS[0], threshold__lte=THRESHOLD_LIMITS[1]),
                name="trend_rule_threshold",
            ),
            models.CheckConstraint(
                condition=Q(grouping__in=NC_GROUPINGS, ticket_kind="", categories=[])
                | (
                    Q(grouping__in=TICKET_GROUPINGS, ticket_kind__in=TicketKind.values, sources=[])
                    & ~Q(categories=[])
                ),
                name="trend_rule_grouping",
            ),
            models.CheckConstraint(condition=Q(name__regex=NOT_BLANK), name="trend_rule_name"),
            models.CheckConstraint(
                condition=Q(retired_at__isnull=True, retired_by__isnull=True, retire_reason="")
                | Q(
                    retired_at__isnull=False,
                    retired_by__isnull=False,
                    retire_reason__regex=NOT_BLANK,
                ),
                name="trend_rule_retired_complete",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_retired(self):
        return self.retired_at is not None

    @property
    def source_labels(self):
        labels = dict(Source.choices)
        return [labels.get(value, value) for value in self.sources]


class TrendDecision(models.TextChoices):
    CAPA_OPENED = "capa_opened", "CAPA opened"
    CAPA_LINKED = "capa_linked", "Linked to a CAPA"
    NO_CAPA = "no_capa", "No CAPA"
    WITHDRAWN = "withdrawn", "Withdrawn"


class Trend(models.Model):
    """A trend rule reached: the rule as it stood (its revision, name, sources, grouping, period,
    threshold), the group (its source and area as first written; `group_key` compares them), the
    first laboratory day counted, when it was reached and how many records it counted, and the CAPA
    decision a supervisor records once: a CAPA opened for it, an open CAPA linked, or no CAPA with
    the reason."""

    number = models.CharField(
        max_length=20,
        blank=True,
        editable=False,
        help_text="TRD- and six digits from the record's sequence; means nothing else.",
    )
    rule = models.ForeignKey(TrendRule, on_delete=models.PROTECT, related_name="trends")
    # The rule's revision when the trend was reached: a later change shows, even one undone.
    rule_revision = models.PositiveIntegerField()
    rule_name = models.CharField(max_length=120)
    sources = models.JSONField(default=list, blank=True)
    grouping = models.CharField(max_length=20, choices=TrendGrouping.choices)
    period_days = models.PositiveSmallIntegerField()
    threshold = models.PositiveSmallIntegerField()
    group_key = models.TextField(blank=True)
    ticket_group = models.TextField(blank=True, default="", db_default="")
    group_source = models.CharField(max_length=30, choices=Source.choices, blank=True)
    group_area = models.CharField(max_length=80, blank=True)
    counted_from = models.DateField("first day counted")
    reached_at = models.DateTimeField()
    count = models.PositiveIntegerField()
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=20, choices=TrendDecision.choices, blank=True)
    capa = models.ForeignKey(
        Capa, null=True, blank=True, on_delete=models.PROTECT, related_name="trends"
    )
    decision_note = models.TextField(blank=True, max_length=2000)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-reached_at", "-pk"]
        default_permissions = ()
        verbose_name = "trend reached"
        verbose_name_plural = "trends reached"
        indexes = [models.Index(fields=["decision", "reached_at"], name="trend_decision_idx")]
        constraints = [
            # One trend of a rule and group waits for its decision at a time.
            models.UniqueConstraint(
                fields=["rule", "group_key"],
                condition=Q(decision=""),
                name="trend_one_waiting",
            ),
            models.CheckConstraint(condition=Q(count__gte=1), name="trend_count"),
            models.CheckConstraint(
                condition=Q(decision="", capa__isnull=True, decision_note="")
                & Q(decided_by__isnull=True, decided_at__isnull=True)
                | Q(
                    decision__in=(TrendDecision.CAPA_OPENED, TrendDecision.CAPA_LINKED),
                    capa__isnull=False,
                    decided_by__isnull=False,
                    decided_at__isnull=False,
                )
                | Q(
                    decision__in=(TrendDecision.NO_CAPA, TrendDecision.WITHDRAWN),
                    capa__isnull=True,
                    decision_note__regex=NOT_BLANK,
                    decided_by__isnull=False,
                    decided_at__isnull=False,
                ),
                name="trend_decision_complete",
            ),
        ]

    def __str__(self):
        return self.number or f"Trend {self.pk}"

    def save(self, *args, **kwargs):
        # A new trend keeps the revision of its rule as read now, unless the caller gave it.
        if self._state.adding and self.rule_revision is None:
            self.rule_revision = self.rule.revision
        super().save(*args, **kwargs)

    @property
    def is_waiting(self):
        return not self.decision

    @property
    def rule_changed(self):
        """Whether its rule changed or was retired after it was reached (the rule read with it)."""
        return self.rule.revision != self.rule_revision

    @property
    def counts_tickets(self):
        return self.grouping in TICKET_GROUPINGS

    @property
    def group_label(self):
        """The group as people read it: "Accessioning", "Complaint", "Accessioning, Complaint",
        or "All counted together"."""
        if self.counts_tickets:
            return self.ticket_group
        parts = []
        if self.grouping in AREA_GROUPINGS:
            parts.append(self.group_area)
        if self.grouping in SOURCE_GROUPINGS:
            parts.append(self.get_group_source_display())
        return ", ".join(parts) or "All counted together"

    @property
    def source_labels(self):
        labels = dict(Source.choices)
        return [labels.get(value, value) for value in self.sources]


class TrendCount(models.Model):
    """A nonconformance or ticket a trend counted. `rule` repeats the trend's, so each rule counts a
    record only once. Never changed or deleted."""

    trend = models.ForeignKey(Trend, on_delete=models.PROTECT, related_name="counted")
    rule = models.ForeignKey(TrendRule, on_delete=models.PROTECT, related_name="+")
    nonconformance = models.ForeignKey(
        Nonconformance, null=True, on_delete=models.PROTECT, related_name="trend_counts"
    )
    ticket = models.ForeignKey(
        "desk.ServiceRequest", null=True, on_delete=models.PROTECT, related_name="trend_counts"
    )
    counted_category = models.ForeignKey(
        "taxonomy.RequestCategory", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["pk"]
        default_permissions = ()
        verbose_name = "record counted in a trend"
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    nonconformance__isnull=False, ticket__isnull=True, counted_category__isnull=True
                )
                | Q(
                    nonconformance__isnull=True,
                    ticket__isnull=False,
                    counted_category__isnull=False,
                ),
                name="trend_count_one_record",
            ),
            models.UniqueConstraint(fields=["rule", "ticket"], name="trend_ticket_once_per_rule"),
            models.UniqueConstraint(
                fields=["rule", "nonconformance"], name="trend_counted_once_per_rule"
            ),
        ]

    def __str__(self):
        return f"{self.nonconformance_id or self.ticket_id} in trend {self.trend_id}"


# ------------------------------------------------------------------------------ recurrence
#
# A CAPA's closing starts a recurrence watch when the laboratory has set a period
# (CapaSettings.recurrence_watch_days) and a nonconformance linked to the CAPA has an area: for that
# many laboratory days after the closing, a nonconformance raised with the same area and source as
# one of them is marked as a possible recurrence (PossibleRecurrence) on both records, and the
# CAPA's owner or a supervisor records once whether it is one. The watch keeps the period and the
# pairs as the closing signed them; reopening the CAPA ends it. nonconformance.recurrence.


class RecurrenceWatch(models.Model):
    """The watch one signed closing of a CAPA started: the period, the moment it began (the
    closing's), the last laboratory day watched and the moment after it (`ends_at`, the start of
    the next laboratory day, fixed at closing: matching compares moments only, so a later change of
    the time zone changes nothing), and the (area, source) pairs it watches for, as the closing
    signed them; ended early when the CAPA was reopened. Never deleted; only its end is recorded,
    once (migration 0010). A reopening by the services records who ended it; the database ends a
    watch itself, with nobody named, when a CAPA leaves Closed otherwise (a release before 0010
    still serving during an upgrade)."""

    capa = models.ForeignKey(Capa, on_delete=models.PROTECT, related_name="recurrence_watches")
    closing = models.OneToOneField(
        CapaClosing, on_delete=models.PROTECT, related_name="recurrence_watch"
    )
    period_days = models.PositiveSmallIntegerField()
    started_at = models.DateTimeField()
    ends_on = models.DateField("last day watched")
    ends_at = models.DateTimeField()
    # The laboratory's time zone at closing (settings.TIME_ZONE), whose days `ends_on` counts and
    # the pages show the watch's days in.
    zone = models.CharField(max_length=64)
    # [{"area": as written on the record, "key": compared(area), "source": Source value}], in the
    # order the closing signed them.
    pairs = models.JSONField(default=list)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["started_at", "pk"]
        default_permissions = ()
        verbose_name = "recurrence watch"
        verbose_name_plural = "recurrence watches"
        constraints = [
            models.CheckConstraint(
                condition=Q(period_days__gte=WATCH_LIMITS[0], period_days__lte=WATCH_LIMITS[1]),
                name="recurrence_watch_period",
            ),
            models.CheckConstraint(
                condition=Q(ended_by__isnull=True) | Q(ended_at__isnull=False),
                name="recurrence_watch_ended_complete",
            ),
            models.CheckConstraint(
                condition=Q(ends_at__gt=F("started_at")), name="recurrence_watch_ends_after"
            ),
            # An early end falls while it was running: from its start to before its natural end.
            models.CheckConstraint(
                condition=Q(ended_at__isnull=True)
                | Q(ended_at__gte=F("started_at"), ended_at__lt=F("ends_at")),
                name="recurrence_watch_ended_while_running",
            ),
        ]

    def __str__(self):
        return f"Recurrence watch {self.pk}"

    @property
    def laboratory_zone(self):
        """The zone its days are counted in: the laboratory's at closing (the closing service
        stores it). A zone that cannot be read, written otherwise, falls back to the laboratory's
        zone now, so the pages still draw."""
        try:
            return ZoneInfo(self.zone)
        except ValueError, ZoneInfoNotFoundError:
            return timezone.get_default_timezone()

    @property
    def started_on(self):
        """The laboratory day it began (the closing's), in the zone it was counted in."""
        return timezone.localdate(self.started_at, self.laboratory_zone)

    def ended_on(self, zone=None):
        """The last laboratory day watched, in the zone it was counted in (`zone` only for a watch
        not saved yet): `ends_on`, or, when reopened before, the day of the last moment it covered
        (it covers moments before `ended_at`, so a reopening at midnight ends it on the day
        before)."""
        zone = zone or self.laboratory_zone
        # The natural last day: `ends_on` as counted at closing, read from the moment it ends in
        # the zone shown (the same day while the stored zone can be read).
        natural = (
            timezone.localdate(self.ends_at - timedelta(microseconds=1), zone)
            if self.ends_at is not None
            else self.ends_on
        )
        if self.ended_at is None:
            return natural
        last = max(self.ended_at - timedelta(microseconds=1), self.started_at)
        return min(natural, timezone.localdate(last, zone))


class RecurrenceDecision(models.TextChoices):
    RECURRENCE = "recurrence", "A recurrence"
    NOT_RECURRENCE = "not_recurrence", "Not a recurrence"


class PossibleRecurrence(models.Model):
    """A nonconformance raised during a CAPA's recurrence watch with an area and source it
    watches for: the area and source the record had when it was marked, who marked it (whoever's
    save raised or reclassified the record) and when, and the decision recorded once by the
    CAPA's owner or a supervisor, with a note. Never deleted (migration 0010)."""

    watch = models.ForeignKey(RecurrenceWatch, on_delete=models.PROTECT, related_name="marks")
    nonconformance = models.ForeignKey(
        Nonconformance, on_delete=models.PROTECT, related_name="possible_recurrences"
    )
    area = models.CharField(max_length=80)
    source = models.CharField(max_length=30, choices=Source.choices)
    marked_at = models.DateTimeField()
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=20, choices=RecurrenceDecision.choices, blank=True)
    decision_note = models.TextField(blank=True, max_length=2000)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["marked_at", "pk"]
        default_permissions = ()
        verbose_name = "possible recurrence"
        indexes = [models.Index(fields=["decision", "marked_at"], name="recurrence_decision_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["watch", "nonconformance"], name="recurrence_marked_once"
            ),
            models.CheckConstraint(
                condition=Q(decision="", decision_note="")
                & Q(decided_by__isnull=True, decided_at__isnull=True)
                | Q(
                    decision__in=RecurrenceDecision.values,
                    decision_note__regex=NOT_BLANK,
                    decided_by__isnull=False,
                    decided_at__isnull=False,
                ),
                name="recurrence_decision_complete",
            ),
        ]

    def __str__(self):
        return f"Possible recurrence {self.pk}"

    @property
    def is_waiting(self):
        return not self.decision


class ProficiencyState(models.TextChoices):
    ANALYST = "analyst", "Awaiting analyst"
    DIRECTOR = "director", "Awaiting director"
    EVALUATION = "evaluation", "Awaiting evaluation"
    ACCEPTABLE = "acceptable", "Acceptable"
    UNACCEPTABLE = "unacceptable", "Unacceptable"


class ProficiencyEvent(models.Model):
    """An external program event, its current attestations and supplied result.

    Corrections keep prior signatures in the event history. The first unacceptable
    evaluation opens one nonconformance which keeps its own independent history.
    """

    program = models.CharField(max_length=160)
    reference = models.CharField(max_length=100)
    due_on = models.DateField()
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        verbose_name="Performing laboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    analyst = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    director = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveIntegerField(default=1)
    analyst_sign_off = models.ForeignKey(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    director_sign_off = models.ForeignKey(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Keep the program's notation and precision. No score arithmetic is performed here.
    score = models.CharField(max_length=80, blank=True)
    acceptable = models.BooleanField(null=True, blank=True)
    evaluation = models.TextField(max_length=4000, blank=True)
    evaluated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    evaluated_at = models.DateTimeField(null=True, blank=True)
    nonconformance = models.OneToOneField(
        Nonconformance,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="proficiency_event",
    )

    class Meta:
        ordering = ["due_on", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(program__regex=NOT_BLANK, reference__regex=NOT_BLANK)
                & ~Q(analyst=F("director")),
                name="proficiency_event_details",
            ),
            models.CheckConstraint(
                condition=Q(director_sign_off__isnull=True) | Q(analyst_sign_off__isnull=False),
                name="proficiency_analyst_first",
            ),
            models.CheckConstraint(
                condition=Q(
                    acceptable__isnull=True,
                    score="",
                    evaluation="",
                    evaluated_by__isnull=True,
                    evaluated_at__isnull=True,
                    nonconformance__isnull=True,
                )
                | (
                    Q(
                        acceptable__isnull=False,
                        score__regex=NOT_BLANK,
                        evaluation__regex=NOT_BLANK,
                        evaluated_by__isnull=False,
                        evaluated_at__isnull=False,
                        director_sign_off__isnull=False,
                    )
                    & (Q(acceptable=True) | Q(nonconformance__isnull=False))
                ),
                name="proficiency_evaluation_complete",
            ),
        ]

    @property
    def number(self):
        return f"PT-{self.pk:06d}"

    @property
    def status(self):
        if not self.analyst_sign_off_id:
            return ProficiencyState.ANALYST.label
        if not self.director_sign_off_id:
            return ProficiencyState.DIRECTOR.label
        if self.acceptable is None:
            return ProficiencyState.EVALUATION.label
        return (
            ProficiencyState.ACCEPTABLE.label
            if self.acceptable
            else ProficiencyState.UNACCEPTABLE.label
        )

    def __str__(self):
        return self.number


class ServiceRisk(models.Model):
    """The original assignment. Each review replaces its date, never its history."""

    description = models.CharField(max_length=240)
    action = models.TextField(max_length=4000)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    first_review_on = models.DateField()
    capa = models.ForeignKey(
        Capa, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(description__regex=NOT_BLANK, action__regex=NOT_BLANK),
                name="service_risk_details",
            ),
        ]

    @property
    def number(self):
        return f"RISK-{self.pk:06d}"


class ServiceRiskReview(models.Model):
    """A dated follow-up or the final decision to retire the risk."""

    risk = models.ForeignKey(ServiceRisk, on_delete=models.PROTECT, related_name="reviews")
    number = models.PositiveIntegerField()
    changes = models.TextField(max_length=4000)
    next_review_on = models.DateField(null=True, blank=True)
    reason = models.TextField(blank=True, max_length=4000)
    capa = models.ForeignKey(
        Capa, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reviewed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["risk", "number"], name="service_risk_review_number"),
            models.CheckConstraint(
                condition=Q(changes__regex=NOT_BLANK)
                & (
                    Q(next_review_on__isnull=False, reason="")
                    | Q(next_review_on__isnull=True, reason__regex=NOT_BLANK)
                ),
                name="service_risk_review_decision",
            ),
        ]
