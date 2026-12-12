"""Internal audits: an optional module (core.modules key "internal_audits").

An internal audit (`AUD-000123`) checks the laboratory's own work against its requirements: its
scope (the areas, processes, and the requirements and documents audited), its criteria, the
planned dates, the lead auditor and the other auditors, and the team responsible for what is
audited with the manager named for it. Each auditor states that they do not audit their own work
(AuditAuditor.stated_at); one who belongs to the responsible team when they state it gives the
reason. The laboratory writes a checklist for each audit (ChecklistQuestion), each question
answered as conforming, a finding, an observation or not examined, with a note. Findings
(`AUD-000123-F2`) carry a class from the laboratory's list (AuditSettings), the requirement, the
evidence and a date for the response.

While the audit is in progress the auditors also list what they examined (ExaminedRecord: a
ticket, a nonconformance, a CAPA, a controlled document or a record in another system, each with a
note) and keep files of it (AuditFile).

Planned, In progress, Reported and Closed: the lead auditor starts the audit, records it with the
other auditors, and prepares the report. Approval (core.signoffs) fixes the audit, its
checklist, what was examined and its findings; the manager named on the audit acknowledges it
(meaning Acknowledged). A finding whose class needs corrective action is answered by a
nonconformance or a CAPA (FindingLink), and every finding is closed by an auditor named on the
audit, or a supervisor, who is not its manager and records that the action was carried out and
checked. The audit closes once its report is acknowledged and every finding is closed or was
withdrawn before the report. Changes go through internal_audits.services, each audited; reads
through internal_audits.selectors. docs/product.md "Internal audits".
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone

from attachments.limits import CEILING_BYTES
from attachments.models import ScanStatus
from nonconformance.models import NOT_BLANK

NUMBER_PREFIX = "AUD-"
FINDING_SEPARATOR = "-F"


class AuditStatus(models.TextChoices):
    PLANNED = "planned", "Planned"
    IN_PROGRESS = "in_progress", "In progress"
    REPORTED = "reported", "Reported"
    CLOSED = "closed", "Closed"


ACTIVE_STATUSES = (AuditStatus.PLANNED, AuditStatus.IN_PROGRESS, AuditStatus.REPORTED)
# Statuses in which the plan, the auditors and the checklist's questions may change.
PLAN_STATUSES = (AuditStatus.PLANNED, AuditStatus.IN_PROGRESS)


class Answer(models.TextChoices):
    CONFORMING = "conforming", "Conforming"
    FINDING = "finding", "Finding"
    OBSERVATION = "observation", "Observation"
    NOT_EXAMINED = "not_examined", "Not examined"


# Answers whose note says what was found or why it was not examined: required.
NOTED_ANSWERS = frozenset({Answer.FINDING, Answer.OBSERVATION, Answer.NOT_EXAMINED})


class Audit(models.Model):
    number = models.CharField(
        max_length=20,
        blank=True,
        editable=False,
        help_text="AUD- and six digits from the record's sequence; means nothing else.",
    )
    title = models.CharField(max_length=160)
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="Performing laboratory",
    )
    areas = models.TextField("areas audited", max_length=1000)
    processes = models.TextField("processes audited", blank=True, max_length=1000)
    requirements = models.TextField(
        "requirements and documents audited", blank=True, max_length=2000
    )
    criteria = models.TextField("audit criteria", max_length=2000)
    planned_from = models.DateField("planned from")
    planned_to = models.DateField("planned to")
    team = models.ForeignKey(
        "teams.Team",
        on_delete=models.PROTECT,
        related_name="internal_audits",
        verbose_name="team responsible",
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="managed_internal_audits",
        help_text="The manager of what is audited, who acknowledges the report.",
    )
    status = models.CharField(
        max_length=20, choices=AuditStatus.choices, default=AuditStatus.PLANNED
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The report: its summary and conclusions, prepared by the lead auditor, and
    # the sign-off (core.models.SignOff, by id) that signed it.
    summary = models.TextField("summary and conclusions", blank=True, max_length=4000)
    reported_at = models.DateTimeField(null=True, blank=True)
    report_sign_off_id = models.BigIntegerField(null=True, blank=True, unique=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledgement_sign_off_id = models.BigIntegerField(null=True, blank=True, unique=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-planned_from", "-pk"]
        verbose_name = "internal audit"
        constraints = [
            models.UniqueConstraint(
                fields=["number"], condition=~Q(number=""), name="internal_audit_number_unique"
            ),
            models.CheckConstraint(
                condition=Q(planned_to__gte=F("planned_from")),
                name="internal_audit_dates_in_order",
                violation_error_message="The audit cannot end before it starts.",
            ),
            models.CheckConstraint(
                condition=Q(started_at__isnull=True, started_by__isnull=True)
                | Q(started_at__isnull=False, started_by__isnull=False),
                name="internal_audit_started_complete",
            ),
            models.CheckConstraint(
                condition=Q(reported_at__isnull=True, report_sign_off_id__isnull=True)
                | Q(reported_at__isnull=False, report_sign_off_id__isnull=False)
                & Q(summary__regex=NOT_BLANK),
                name="internal_audit_reported_complete",
            ),
            models.CheckConstraint(
                condition=Q(acknowledged_at__isnull=True, acknowledgement_sign_off_id__isnull=True)
                | Q(acknowledged_at__isnull=False, acknowledgement_sign_off_id__isnull=False)
                & Q(reported_at__isnull=False),
                name="internal_audit_acknowledged_complete",
            ),
            # Each status with exactly the steps it has taken.
            models.CheckConstraint(
                condition=Q(status=AuditStatus.PLANNED, started_at__isnull=True)
                & Q(reported_at__isnull=True, closed_at__isnull=True)
                | Q(status=AuditStatus.IN_PROGRESS, started_at__isnull=False)
                & Q(reported_at__isnull=True, closed_at__isnull=True)
                | Q(status=AuditStatus.REPORTED, started_at__isnull=False)
                & Q(reported_at__isnull=False, closed_at__isnull=True)
                | Q(status=AuditStatus.CLOSED, started_at__isnull=False)
                & Q(reported_at__isnull=False, acknowledged_at__isnull=False)
                & Q(closed_at__isnull=False),
                name="internal_audit_status_steps",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "-planned_from"], name="internal_audit_status"),
        ]

    def __str__(self):
        return self.number or f"Internal audit {self.pk}"

    @property
    def is_closed(self):
        return self.status == AuditStatus.CLOSED

    @property
    def is_reported(self):
        return self.report_sign_off_id is not None


class AuditAuditor(models.Model):
    """A person named as an auditor on an audit, the lead auditor or another, and their statement
    that they do not audit their own work in it: when they made it, whether they belonged to the
    team responsible for what is audited at that moment, and then the reason they audit it all
    the same. Removing an auditor keeps the row with who removed them and when."""

    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, related_name="auditors")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    is_lead = models.BooleanField("lead auditor", default=False)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    stated_at = models.DateTimeField(null=True, blank=True)
    stated_in_team = models.BooleanField(null=True, blank=True)
    statement_reason = models.TextField(blank=True, max_length=1000)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-is_lead", "added_at", "pk"]
        verbose_name = "auditor"
        constraints = [
            models.UniqueConstraint(
                fields=["audit", "user"],
                condition=Q(removed_at__isnull=True),
                name="internal_audit_auditor_once",
                violation_error_message="This person is already an auditor on this audit.",
            ),
            models.UniqueConstraint(
                fields=["audit"],
                condition=Q(is_lead=True, removed_at__isnull=True),
                name="internal_audit_one_lead",
                violation_error_message="An audit has one lead auditor.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True)
                | Q(removed_at__isnull=False, removed_by__isnull=False),
                name="internal_audit_auditor_removal_complete",
            ),
            models.CheckConstraint(
                condition=Q(stated_at__isnull=True, stated_in_team__isnull=True)
                & Q(statement_reason="")
                | Q(stated_at__isnull=False, stated_in_team=False, statement_reason="")
                | Q(stated_at__isnull=False, stated_in_team=True)
                & Q(statement_reason__regex=NOT_BLANK),
                name="internal_audit_statement_complete",
            ),
        ]

    def __str__(self):
        return f"Auditor {self.pk}"


class ChecklistQuestion(models.Model):
    """One question of an audit's checklist, numbered in the audit, with its answer and note.
    Removing a question that has no answer keeps the row with who removed it and when."""

    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, related_name="questions")
    number = models.PositiveIntegerField()
    text = models.TextField("question", max_length=1000)
    reference = models.CharField(
        "requirement or clause",
        max_length=200,
        blank=True,
        help_text="Where the question comes from.",
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    answer = models.CharField(max_length=20, choices=Answer.choices, blank=True)
    note = models.TextField(blank=True, max_length=2000)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    answered_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["number"]
        verbose_name = "checklist question"
        constraints = [
            models.UniqueConstraint(
                fields=["audit", "number"], name="internal_audit_question_once"
            ),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="internal_audit_question_number"
            ),
            models.CheckConstraint(
                condition=Q(answer="", note="", answered_by__isnull=True)
                & Q(answered_at__isnull=True)
                | ~Q(answer="") & Q(answered_by__isnull=False, answered_at__isnull=False),
                name="internal_audit_answer_complete",
            ),
            models.CheckConstraint(
                condition=Q(answer__in=["", Answer.CONFORMING]) | Q(note__regex=NOT_BLANK),
                name="internal_audit_answer_noted",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True)
                | Q(removed_at__isnull=False, removed_by__isnull=False, answer=""),
                name="internal_audit_question_removal_complete",
            ),
        ]

    def __str__(self):
        return f"Question {self.number} of audit {self.audit_id}"


class Finding(models.Model):
    """A finding of an audit (`AUD-000123-F2`, numbered in the audit): what was found, its class
    from the laboratory's list as chosen when recorded (with whether that class needs corrective
    action), the requirement, the evidence and the date for the response. Withdrawn before the
    report with a reason, or closed after it by an auditor, never deleted."""

    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, related_name="findings")
    number = models.PositiveIntegerField()
    question = models.ForeignKey(
        ChecklistQuestion,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="findings",
    )
    statement = models.TextField("what was found", max_length=1000)
    # The class from the laboratory's list (AuditSettings.finding_classes) as chosen when recorded,
    # kept as written with whether it needs corrective action: a later change to the list does not
    # change it.
    finding_class = models.CharField("class", max_length=80)
    needs_action = models.BooleanField("needs corrective action")
    requirement = models.TextField(max_length=1000)
    evidence = models.TextField(max_length=4000)
    respond_by = models.DateField("response due", null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawal_reason = models.TextField(blank=True, max_length=2000)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    closure_note = models.TextField(blank=True, max_length=4000)

    class Meta:
        ordering = ["audit", "number"]
        verbose_name = "audit finding"
        constraints = [
            models.UniqueConstraint(fields=["audit", "number"], name="internal_audit_finding_once"),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="internal_audit_finding_number"
            ),
            models.CheckConstraint(
                condition=Q(needs_action=False) | Q(respond_by__isnull=False),
                name="internal_audit_finding_response_due",
                violation_error_message=(
                    "A finding that needs corrective action has a response date."
                ),
            ),
            models.CheckConstraint(
                condition=Q(withdrawn_at__isnull=True, withdrawn_by__isnull=True)
                & Q(withdrawal_reason="")
                | Q(withdrawn_at__isnull=False, withdrawn_by__isnull=False)
                & Q(withdrawal_reason__regex=NOT_BLANK),
                name="internal_audit_finding_withdrawal_complete",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True, closed_by__isnull=True, closure_note="")
                | Q(closed_at__isnull=False, closed_by__isnull=False)
                & Q(closure_note__regex=NOT_BLANK),
                name="internal_audit_finding_closing_complete",
            ),
            models.CheckConstraint(
                condition=Q(withdrawn_at__isnull=True) | Q(closed_at__isnull=True),
                name="internal_audit_finding_withdrawn_or_closed",
            ),
        ]
        indexes = [
            models.Index(fields=["closed_at", "respond_by"], name="internal_audit_finding_due"),
        ]

    def __str__(self):
        return f"Finding {self.number} of audit {self.audit_id}"

    @property
    def is_live(self):
        """Neither withdrawn nor closed."""
        return self.withdrawn_at is None and self.closed_at is None


def finding_code(audit_number, number):
    """`AUD-000123-F2`."""
    return f"{audit_number}{FINDING_SEPARATOR}{number}"


class FindingLink(models.Model):
    """The nonconformance or the CAPA that answers a finding (exactly one of the two). Removing
    one keeps the row with who removed it and why."""

    finding = models.ForeignKey(Finding, on_delete=models.PROTECT, related_name="links")
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_finding_links",
    )
    capa = models.ForeignKey(
        "nonconformance.Capa",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_finding_links",
    )
    # Whether the record was opened from the finding (True) or an existing one linked.
    opened_from_finding = models.BooleanField(default=False)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True, max_length=2000)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "record answering a finding"
        constraints = [
            models.CheckConstraint(
                condition=Q(nonconformance__isnull=False, capa__isnull=True)
                | Q(nonconformance__isnull=True, capa__isnull=False),
                name="internal_audit_link_one_record",
            ),
            models.UniqueConstraint(
                fields=["finding", "nonconformance"],
                condition=Q(removed_at__isnull=True, nonconformance__isnull=False),
                name="internal_audit_link_nc_once",
                violation_error_message="This nonconformance is already linked to this finding.",
            ),
            models.UniqueConstraint(
                fields=["finding", "capa"],
                condition=Q(removed_at__isnull=True, capa__isnull=False),
                name="internal_audit_link_capa_once",
                violation_error_message="This CAPA is already linked to this finding.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False)
                & Q(removal_reason__regex=NOT_BLANK),
                name="internal_audit_link_removal_complete",
            ),
        ]
        indexes = [
            models.Index(fields=["nonconformance", "removed_at"], name="internal_audit_link_nc"),
            models.Index(fields=["capa", "removed_at"], name="internal_audit_link_capa"),
        ]

    def __str__(self):
        return f"Finding link {self.pk}"


class AuditSettings(models.Model):
    """The laboratory's list of finding classes, kept by supervisors: those that need corrective
    action (such as a nonconformity) and those that need none (such as an observation or an
    opportunity for improvement), each list in the laboratory's order. The product ships none. One
    row (pk 1), created when first saved."""

    action_classes = models.JSONField(default=list, blank=True)
    other_classes = models.JSONField(default=list, blank=True)
    revision = models.PositiveIntegerField(default=1)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "internal audit settings"
        verbose_name_plural = "internal audit settings"
        constraints = [
            models.CheckConstraint(condition=Q(pk=1), name="internal_audit_settings_single"),
        ]

    def __str__(self):
        return "Internal audit settings"


# ------------------------------------------------------------------------------ what was examined


class ExaminedKind(models.TextChoices):
    TICKET = "ticket", "Ticket"
    NONCONFORMANCE = "nonconformance", "Nonconformance"
    CAPA = "capa", "CAPA"
    DOCUMENT = "document", "Controlled document"
    RECORD = "record", "Record in another system"


# The one column each kind names; every other target column is empty (the version goes with a
# document only, and may be empty: a document with no version in effect when it was examined).
EXAMINED_TARGETS = {
    ExaminedKind.TICKET: "request",
    ExaminedKind.NONCONFORMANCE: "nonconformance",
    ExaminedKind.CAPA: "capa",
    ExaminedKind.DOCUMENT: "document",
    ExaminedKind.RECORD: "link",
}


def _only(kind):
    """The condition that a row of `kind` names its own target and no other."""
    named = EXAMINED_TARGETS[kind]
    condition = Q(kind=kind, **{f"{named}__isnull": False})
    for column in EXAMINED_TARGETS.values():
        if column != named:
            condition &= Q(**{f"{column}__isnull": True})
    if kind != ExaminedKind.DOCUMENT:
        condition &= Q(version__isnull=True)
    return condition


def examined_now():
    """When a record examined is added, read when called (the clock a seed sets included): the
    service reads it once and gives the row the moment it chose the document's version from."""
    return timezone.now()


class ExaminedRecord(models.Model):
    """Something an auditor examined in the audit: a ticket, a nonconformance, a CAPA, a controlled
    document (with the version in effect that day, when there was one) or a record in one of the
    laboratory's other systems (links.ExternalRecordLink, never person-level), with a note on what
    was looked at. Added and removed (with a reason, the row kept) by the auditors while the audit
    is in progress; the report signs those listed then. A ticket shows only to a reader who may
    open it."""

    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, related_name="examined")
    kind = models.CharField(max_length=20, choices=ExaminedKind.choices)
    request = models.ForeignKey(
        "desk.ServiceRequest",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    capa = models.ForeignKey(
        "nonconformance.Capa", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    version = models.ForeignKey(
        "documents.Version",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text="The document's version in effect on the day it was examined.",
    )
    link = models.ForeignKey(
        "links.ExternalRecordLink",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_examined",
    )
    note = models.TextField("what was looked at", blank=True, max_length=1000)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(default=examined_now, editable=False)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True, max_length=2000)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "record examined in an audit"
        constraints = [
            models.CheckConstraint(
                condition=_only(ExaminedKind.TICKET)
                | _only(ExaminedKind.NONCONFORMANCE)
                | _only(ExaminedKind.CAPA)
                | _only(ExaminedKind.DOCUMENT)
                | _only(ExaminedKind.RECORD),
                name="internal_audit_examined_one_target",
            ),
            *(
                models.UniqueConstraint(
                    fields=["audit", column],
                    condition=Q(removed_at__isnull=True, **{f"{column}__isnull": False}),
                    name=f"internal_audit_examined_{column}_once",
                    violation_error_message="This is listed as examined already.",
                )
                for column in EXAMINED_TARGETS.values()
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False)
                & Q(removal_reason__regex=NOT_BLANK),
                name="internal_audit_examined_removal_complete",
            ),
        ]
        indexes = [models.Index(fields=["link", "added_at"], name="internal_audit_examined_link")]

    def __str__(self):
        # Never the record's number, identifier or the note: they reach admin titles and logs.
        return f"Examined record {self.pk}"


class AuditFile(models.Model):
    """A file kept on an audit as part of what was examined: a photo of a logbook page, a printout,
    a completed form. Added by the auditors while the audit is in progress, with a short
    description; inspected from its bytes and given a checksum as a nonconformance's files are
    (attachments.inspection). Never changed or deleted: a supervisor may withdraw it once, with a
    reason, at any time (migration 0002's trigger allows only that). Its bytes are in
    AuditFileBlob, read for scans and authorized downloads."""

    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, related_name="files")
    description = models.CharField(max_length=200)
    # Shown to readers of the audit; never used for storage or the download name.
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
        verbose_name = "internal audit file"
        constraints = [
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES), name="internal_audit_file_size"
            ),
            models.CheckConstraint(
                condition=Q(
                    withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawal_reason=""
                )
                | Q(withdrawn_at__isnull=False, withdrawn_by__isnull=False)
                & Q(withdrawal_reason__regex=NOT_BLANK),
                name="internal_audit_file_withdrawal_complete",
            ),
        ]

    def __str__(self):
        # Never the file name or description: they reach admin titles and logs.
        return f"Audit file {self.pk}"

    @property
    def is_withdrawn(self):
        return self.withdrawn_at is not None

    @property
    def download_name(self):
        """A generated name from the audit's number and the file's id, never the file's own name:
        "AUD-000123-file-7.pdf"."""
        return f"{self.audit.number or 'audit'}-file-{self.pk}.{self.extension}"


class AuditFileBlob(models.Model):
    file = models.OneToOneField(
        AuditFile, primary_key=True, on_delete=models.PROTECT, related_name="blob"
    )
    data = models.BinaryField()

    def __str__(self):
        return f"Bytes of audit file {self.file_id}"


class AuditFileDownload(models.Model):
    """One download of an audit's file (views.file_download): who, when, which file and the
    request ID; never what the file holds. Supervisors read them on the audit's Who downloaded its
    files page. As a nonconformance's FileDownload: the database refuses to change or delete a row
    (migration 0002), and it is written with the answer it is about (core.access.keep)."""

    id = models.BigAutoField(primary_key=True)
    occurred_at = models.DateTimeField(db_default=Now())
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,
        related_name="+",
    )
    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, db_index=False, related_name="+")
    file = models.ForeignKey(AuditFile, on_delete=models.PROTECT, related_name="downloads")
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by views.file_download: no model permission to grant, and no admin.
        default_permissions = ()
        indexes = [models.Index(fields=["audit", "-id"], name="internal_audit_file_download")]

    def __str__(self):
        return f"Download {self.pk} of audit file {self.file_id}"


# ------------------------------------------------------------------------------ the programme
#
# The audit programme (docs/product.md "Audit programme"): for a period the laboratory sets, the
# areas, processes and requirements to cover (ProgrammeItem), each with how many audits fall due in
# the period and the reason for that frequency; approved with a supervisor's sign-off (meaning
# Approved), each approved revision kept (ProgrammeApproval, with the sign-off that holds what it
# signed); audits planned from its approved items (AuditCoverage, part of an audit's plan). Changes
# go through internal_audits.programme_services, each audited; reads through
# internal_audits.selectors.

PROGRAMME_PREFIX = "PRG-"
# A programme's period: at most three years (TNI 2016 V1M2 §4.14.1 normally completes the cycle in
# one year; the laboratory sets its own).
PERIOD_DAYS_LIMIT = 1096
AUDITS_DUE_LIMIT = 12


class ProgrammeStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    APPROVED = "approved", "Approved"
    CHANGED = "changed", "Changed since approval"


class Factor(models.TextChoices):
    """What an item's frequency takes into account (ISO/IEC 17025:2017 §8.8.2 a; ISO 15189:2022
    §8.8.3): the laboratory ticks those that apply and gives its reason in words."""

    IMPORTANCE = "importance", "Importance and risk"
    CHANGES = "changes", "Changes affecting it"
    PREVIOUS_RESULTS = "previous_results", "Results of previous audits"
    NONCONFORMANCES = "nonconformances", "Nonconformances and incidents"
    COMPLAINTS = "complaints", "Complaints"
    EXTERNAL = "external", "External assessments"


class Programme(models.Model):
    """An audit programme for a period (`PRG-000123`): its title, the period, and how audits are
    carried out, who is responsible and how they are reported (approach). Draft until a supervisor
    first approves it; Approved as approved; Changed since approval once anything in it changes
    after an approval, until it is approved again. approved_revision is the number of the last
    approved revision (0 before the first)."""

    number = models.CharField(
        max_length=20,
        blank=True,
        editable=False,
        help_text="PRG- and six digits from the record's sequence; means nothing else.",
    )
    title = models.CharField(max_length=160)
    period_from = models.DateField("period from")
    period_to = models.DateField("period to")
    approach = models.TextField("methods, responsibilities and reporting", max_length=4000)
    status = models.CharField(
        max_length=20, choices=ProgrammeStatus.choices, default=ProgrammeStatus.DRAFT
    )
    approved_revision = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-period_from", "-pk"]
        verbose_name = "audit programme"
        constraints = [
            models.UniqueConstraint(
                fields=["number"], condition=~Q(number=""), name="audit_programme_number_unique"
            ),
            models.CheckConstraint(
                condition=Q(period_to__gte=F("period_from")),
                name="audit_programme_period_in_order",
                violation_error_message="The period cannot end before it starts.",
            ),
            models.CheckConstraint(
                condition=Q(status=ProgrammeStatus.DRAFT, approved_revision=0)
                | Q(
                    status__in=[ProgrammeStatus.APPROVED, ProgrammeStatus.CHANGED],
                    approved_revision__gte=1,
                ),
                name="audit_programme_status_approved",
            ),
            models.CheckConstraint(
                condition=Q(title__regex=NOT_BLANK) & Q(approach__regex=NOT_BLANK),
                name="audit_programme_text_given",
            ),
        ]

    def __str__(self):
        return self.number or f"Audit programme {self.pk}"


class ProgrammeItem(models.Model):
    """An area, process or requirement the programme covers (numbered in the programme): how many
    audits of it fall due in the period (the period split into that many equal parts, one audit in
    each), what that frequency takes into account and why. approved_in is the revision that first
    approved it (None until then): audits are planned only from approved items. Removing one keeps
    the row with who removed it, when and why, and the audits planned from it keep it."""

    programme = models.ForeignKey(Programme, on_delete=models.PROTECT, related_name="items")
    number = models.PositiveIntegerField()
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="Performing laboratory",
    )
    area = models.CharField("area", max_length=80)
    processes = models.TextField("processes", blank=True, max_length=1000)
    requirements = models.TextField("requirements and documents", blank=True, max_length=2000)
    audits_due = models.PositiveSmallIntegerField("audits in the period")
    factors = models.JSONField(default=list, blank=True)
    reason = models.TextField("reason for the frequency", max_length=1000)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    approved_in = models.PositiveIntegerField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removal_reason = models.TextField(blank=True, max_length=2000)

    class Meta:
        ordering = ["number"]
        verbose_name = "programme item"
        constraints = [
            models.UniqueConstraint(
                fields=["programme", "number"], name="audit_programme_item_number"
            ),
            models.CheckConstraint(
                condition=Q(audits_due__gte=1, audits_due__lte=AUDITS_DUE_LIMIT),
                name="audit_programme_item_audits_due",
                violation_error_message="Choose from 1 to 12 audits in the period.",
            ),
            models.CheckConstraint(
                condition=Q(area__regex=NOT_BLANK) & Q(reason__regex=NOT_BLANK),
                name="audit_programme_item_text_given",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(removed_at__isnull=False, removed_by__isnull=False)
                & Q(removal_reason__regex=NOT_BLANK),
                name="audit_programme_item_removal_complete",
            ),
            models.CheckConstraint(
                condition=Q(approved_in__isnull=True) | Q(approved_in__gte=1),
                name="audit_programme_item_approved_in",
            ),
        ]

    def __str__(self):
        return f"Programme item {self.pk}"

    @property
    def is_live(self):
        return self.removed_at is None


class ProgrammeApproval(models.Model):
    """One approved revision of a programme: its number (1, 2, ...) and the sign-off that approved
    it (core.models.SignOff, by id: what was signed, by whom, when and its checksum are there).
    Never changed or deleted (migration 0003)."""

    programme = models.ForeignKey(Programme, on_delete=models.PROTECT, related_name="approvals")
    number = models.PositiveIntegerField()
    sign_off_id = models.BigIntegerField(unique=True)

    class Meta:
        ordering = ["number"]
        default_permissions = ()
        verbose_name = "approved programme revision"
        constraints = [
            models.UniqueConstraint(
                fields=["programme", "number"], name="audit_programme_approval_once"
            ),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="audit_programme_approval_number"
            ),
        ]

    def __str__(self):
        return f"Revision {self.number} of {self.programme_id}"


class AuditCoverage(models.Model):
    """An approved programme item an audit is planned from, part of the audit's plan: chosen while
    the audit is Planned or In progress and fixed once its report is signed. Taking it off the plan
    keeps the row with who did it and when."""

    audit = models.ForeignKey(Audit, on_delete=models.PROTECT, related_name="coverage")
    item = models.ForeignKey(ProgrammeItem, on_delete=models.PROTECT, related_name="coverage")
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["added_at", "pk"]
        verbose_name = "programme item covered"
        constraints = [
            models.UniqueConstraint(
                fields=["audit", "item"],
                condition=Q(removed_at__isnull=True),
                name="audit_coverage_once",
                violation_error_message="This audit is already planned from this item.",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True)
                | Q(removed_at__isnull=False, removed_by__isnull=False),
                name="audit_coverage_removal_complete",
            ),
        ]
        indexes = [models.Index(fields=["item", "removed_at"], name="audit_coverage_item")]

    def __str__(self):
        return f"Coverage {self.pk}"


def assessment_number(pk):
    return f"EXT-{pk:06d}"


class ExternalAssessment(models.Model):
    """A visit by an outside body, with one revision covering all its findings and links."""

    class Kind(models.TextChoices):
        INSPECTION = "inspection", "Inspection"
        ACCREDITATION = "accreditation", "Accreditation visit"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    body = models.CharField(max_length=160)
    visited_on = models.DateField()
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-visited_on", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    kind__in=["inspection", "accreditation"], body__regex=NOT_BLANK, revision__gt=0
                ),
                name="external_assessment_complete",
            ),
        ]

    @property
    def number(self):
        return assessment_number(self.pk)

    def __str__(self):
        return self.number


class ExternalFinding(models.Model):
    assessment = models.ForeignKey(
        ExternalAssessment, on_delete=models.PROTECT, related_name="findings"
    )
    reference = models.CharField(max_length=80)
    statement = models.TextField(max_length=4000)
    due_on = models.DateField()
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    plan = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    completion_note = models.TextField(blank=True, max_length=4000)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawal_reason = models.TextField(blank=True, max_length=1000)

    class Meta:
        ordering = ["pk"]
        indexes = [
            models.Index(
                fields=["owner", "due_on"],
                condition=Q(completed_at__isnull=True, withdrawn_at__isnull=True),
                name="external_finding_owner_due",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    reference__regex=NOT_BLANK, statement__regex=NOT_BLANK, plan__regex=NOT_BLANK
                ),
                name="external_finding_details",
            ),
            models.CheckConstraint(
                condition=Q(
                    completed_at__isnull=True, completed_by__isnull=True, completion_note=""
                )
                | Q(
                    completed_at__isnull=False,
                    completed_by__isnull=False,
                    completion_note__regex=NOT_BLANK,
                    withdrawn_at__isnull=True,
                ),
                name="external_finding_completion",
            ),
            models.CheckConstraint(
                condition=Q(
                    withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawal_reason=""
                )
                | Q(
                    withdrawn_at__isnull=False,
                    withdrawn_by__isnull=False,
                    withdrawal_reason__regex=NOT_BLANK,
                ),
                name="external_finding_withdrawal",
            ),
        ]

    @property
    def is_open(self):
        return self.completed_at is None and self.withdrawn_at is None

    @property
    def number(self):
        return finding_code(assessment_number(self.assessment_id), self.pk)

    def __str__(self):
        return self.number


class ExternalFindingLink(models.Model):
    finding = models.ForeignKey(ExternalFinding, on_delete=models.PROTECT, related_name="links")
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="external_finding_links",
    )
    capa = models.ForeignKey(
        "nonconformance.Capa",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="external_finding_links",
    )
    added_at = models.DateTimeField(auto_now_add=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    removal_reason = models.TextField(blank=True, max_length=2000)

    class Meta:
        ordering = ["added_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(nonconformance__isnull=False, capa__isnull=True)
                | Q(nonconformance__isnull=True, capa__isnull=False),
                name="external_link_one_record",
            ),
            models.UniqueConstraint(
                fields=["finding", "nonconformance"],
                condition=Q(removed_at__isnull=True, nonconformance__isnull=False),
                name="external_link_nc_once",
            ),
            models.UniqueConstraint(
                fields=["finding", "capa"],
                condition=Q(removed_at__isnull=True, capa__isnull=False),
                name="external_link_capa_once",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(
                    removed_at__isnull=False,
                    removed_by__isnull=False,
                    removal_reason__regex=NOT_BLANK,
                ),
                name="external_link_removal",
            ),
        ]
