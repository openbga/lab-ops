"""Nonconformance and corrective action: an optional module (core.modules key "nonconformance").

A nonconformance (`NC-000123`) records a problem in the laboratory's work: where it came from,
what was done to contain it, whether results already reported were affected and whether the
client was told, its root cause, the actions taken with a person and a due date, and a check
that they worked. Someone other than its owner closes it. Changes go through
nonconformance.services, each audited with the values before and after; reads through
nonconformance.selectors. docs/product.md "Nonconformance and corrective action".
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now

from attachments.limits import CEILING_BYTES
from attachments.models import ScanStatus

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
    table, so no query on files or records loads them by accident; only the download reads them,
    one file at a time."""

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
