"""Controlled documents: an optional module (core.modules key "documents").

A document has a permanent type and number assigned by the laboratory. Its content is a file,
uploaded as a version with a change summary. A version goes from Draft to In review, is approved
by someone allowed to approve that type of document (a sign-off, core.signoffs), and takes
effect on a date. The version it replaces is retired on that date. An unused version is
withdrawn with a reason. Nothing is deleted, and a version's file and facts never change after
upload (database triggers, migration 0001).

Changes go through documents.services, each audited with the values before and after; reads
through documents.selectors. docs/product.md "Controlled documents".
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from accounts.roles import ROLE_LABELS, ROLES
from attachments.limits import CEILING_BYTES


class DocumentType(models.TextChoices):
    PROCEDURE = "procedure", "Procedure"
    POLICY = "policy", "Policy"
    FORM = "form", "Form"
    EXTERNAL = "external", "External document"
    CLIENT_INSTRUCTION = "client_instruction", "Instruction for clients"


# The capability (accounts.roles.CAPABILITIES) that allows approving each type.
APPROVER_CAPABILITIES = {
    DocumentType.PROCEDURE: "approve_procedures",
    DocumentType.POLICY: "approve_policies",
    DocumentType.FORM: "approve_forms",
    DocumentType.EXTERNAL: "approve_external_documents",
    DocumentType.CLIENT_INSTRUCTION: "approve_client_instructions",
}


class VersionState(models.TextChoices):
    """The stored state of a version. An approved version is Approved until an effective date is
    set, then Effective from that date and Retired from its retirement date (Version.status)."""

    DRAFT = "draft", "Draft"
    IN_REVIEW = "in_review", "In review"
    APPROVED = "approved", "Approved"
    WITHDRAWN = "withdrawn", "Withdrawn"


# Versions not yet effective that block a new one: at most one per document (constraint
# document_one_open; a version scheduled for a later date is checked by the service).
OPEN_STATES = (VersionState.DRAFT, VersionState.IN_REVIEW)

# The longest review period a supervisor can set, in months (five years).
REVIEW_MONTHS_MOST = 60


class ReviewOutcome(models.TextChoices):
    """What a periodic review of the version in effect found."""

    NO_CHANGE = "no_change", "No change needed"
    REVISION_NEEDED = "revision_needed", "Revision needed"


class Document(models.Model):
    number = models.CharField(
        max_length=40,
        help_text="The laboratory's own number for the document, such as SOP-CHEM-012.",
    )
    title = models.CharField(max_length=200)
    doc_type = models.CharField("type", max_length=20, choices=DocumentType.choices)
    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="Performing laboratory",
    )
    owner_team = models.ForeignKey(
        "teams.Team", on_delete=models.PROTECT, related_name="documents", verbose_name="owner team"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # From this day on (the deployment's calendar) the document is retired: no version of it is
    # current and it takes no new version. Set once, with who and why.
    retired_on = models.DateField(null=True, blank=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    retirement_reason = models.TextField(blank=True, max_length=2000)
    # How often the version in effect is reviewed, in months; None: no review period (the
    # default: the laboratory sets one where its rules or its own policy ask for it). Set by a
    # supervisor with a reason (services.set_review_period); the next review falls due this many
    # months after the version took effect or after its last review that found no change needed
    # (selectors.with_review).
    review_months = models.PositiveSmallIntegerField("review period", null=True, blank=True)
    # Advances with every change to the document or one of its versions: the stale-edit check of
    # every form of its page.
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["number", "pk"]
        verbose_name = "controlled document"
        constraints = [
            models.CheckConstraint(
                condition=Q(review_months__isnull=True)
                | Q(review_months__gte=1, review_months__lte=REVIEW_MONTHS_MOST),
                name="document_review_months",
            ),
            models.UniqueConstraint(
                Lower("number"),
                name="document_number_unique",
                violation_error_message="Another document has this number.",
            ),
            models.CheckConstraint(
                condition=Q(doc_type__in=DocumentType.values), name="document_type"
            ),
            models.CheckConstraint(
                condition=Q(retired_on__isnull=True, retired_by__isnull=True, retirement_reason="")
                | Q(retired_on__isnull=False, retired_by__isnull=False) & ~Q(retirement_reason=""),
                name="document_retirement_complete",
            ),
        ]
        indexes = [models.Index(fields=["doc_type", "number"], name="document_type_number")]

    def __str__(self):
        return self.number

    @property
    def laboratory_label(self):
        from locations.quality import label

        return label(self.laboratory)

    def is_retired(self, today):
        return self.retired_on is not None and self.retired_on <= today


class Version(models.Model):
    """One version of a document: its file, as uploaded, and where it stands. The file's bytes are
    in VersionFile, a separate table, so no query on versions loads them by accident."""

    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="versions")
    label = models.CharField(
        "version",
        max_length=20,
        help_text="As the document itself names it, such as 3 or 2.1.",
    )
    change_summary = models.TextField(max_length=2000)
    # Whether people need to read this version, recorded once by the supervisor who uploads it
    # (yes unless they say otherwise) and shown to its approver, who signs it with the version
    # (services.signed_facts). None: uploaded before the question was asked. The database gives a
    # new row yes when its insert leaves the column out (a worker of the previous release), refuses
    # None for a new version, any change, and an approval signed with another answer or without
    # the answer No (migration 0003).
    needs_reading = models.BooleanField(null=True, blank=True, db_default=True)
    state = models.CharField(
        max_length=20, choices=VersionState.choices, default=VersionState.DRAFT
    )
    # The file, decided from its bytes at upload (attachments.inspection). The name is shown to
    # readers of the version; the download uses a generated name.
    original_name = models.CharField(max_length=200)
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    # The approver's sign-off (core.signoffs), with what they signed.
    approval = models.OneToOneField(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A signed return ends a version in review. A supervisor's ordinary withdrawal
    # and withdrawals predating signed returns have no rejection.
    rejection = models.OneToOneField(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawal_reason = models.TextField(blank=True, max_length=2000)
    # The first day it is in effect (the deployment's calendar), set once after approval.
    effective_from = models.DateField(null=True, blank=True)
    scheduled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    scheduled_at = models.DateTimeField(null=True, blank=True)
    # The first day it is no longer in effect: the effective date of the version that replaces
    # it, or the document's retirement date. Set once.
    retired_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["document", "pk"]
        verbose_name = "document version"
        constraints = [
            models.UniqueConstraint(
                "document",
                Lower("label"),
                condition=~Q(state=VersionState.WITHDRAWN),
                name="document_version_label_unique",
                violation_error_message="Another version of this document has this label.",
            ),
            models.UniqueConstraint(
                fields=["document"],
                condition=Q(state__in=OPEN_STATES)
                | Q(state=VersionState.APPROVED, effective_from__isnull=True),
                name="document_one_open_version",
                violation_error_message="This document already has a version on its way.",
            ),
            models.UniqueConstraint(
                fields=["document"],
                condition=Q(effective_from__isnull=False, retired_on__isnull=True),
                name="document_one_unretired_version",
            ),
            models.CheckConstraint(
                condition=Q(state__in=VersionState.values), name="document_version_state"
            ),
            models.CheckConstraint(
                condition=Q(size__gt=0, size__lte=CEILING_BYTES), name="document_version_size"
            ),
            models.CheckConstraint(
                condition=~Q(state=VersionState.APPROVED) | Q(approval__isnull=False),
                name="document_version_approved_signed",
            ),
            models.CheckConstraint(
                condition=Q(
                    state=VersionState.DRAFT, submitted_at__isnull=True, submitted_by__isnull=True
                )
                | Q(
                    state__in=(VersionState.IN_REVIEW, VersionState.APPROVED),
                    submitted_at__isnull=False,
                    submitted_by__isnull=False,
                )
                | Q(
                    state=VersionState.WITHDRAWN,
                    submitted_at__isnull=True,
                    submitted_by__isnull=True,
                )
                | Q(
                    state=VersionState.WITHDRAWN,
                    submitted_at__isnull=False,
                    submitted_by__isnull=False,
                ),
                name="document_version_submitted",
            ),
            models.CheckConstraint(
                condition=Q(
                    withdrawn_at__isnull=True, withdrawn_by__isnull=True, withdrawal_reason=""
                )
                | Q(state=VersionState.WITHDRAWN, withdrawn_at__isnull=False)
                & Q(withdrawn_by__isnull=False)
                & ~Q(withdrawal_reason=""),
                name="document_version_withdrawal_complete",
            ),
            models.CheckConstraint(
                condition=~Q(state=VersionState.WITHDRAWN) | Q(withdrawn_at__isnull=False),
                name="document_version_withdrawn",
            ),
            models.CheckConstraint(
                condition=Q(
                    effective_from__isnull=True,
                    scheduled_by__isnull=True,
                    scheduled_at__isnull=True,
                )
                | Q(
                    effective_from__isnull=False,
                    scheduled_by__isnull=False,
                    scheduled_at__isnull=False,
                    state=VersionState.APPROVED,
                ),
                name="document_version_effective_complete",
            ),
            models.CheckConstraint(
                condition=Q(retired_on__isnull=True)
                | Q(effective_from__isnull=False, retired_on__gte=F("effective_from")),
                name="document_version_retired_after_effective",
            ),
        ]
        indexes = [
            models.Index(fields=["state", "document"], name="document_version_state_doc"),
        ]

    def __str__(self):
        # Never the file name: it reaches admin titles and logs.
        return f"Version {self.pk}"

    def status(self, today):
        """Where the version stands on `today`: draft, in_review, withdrawn, approved (no
        effective date yet), scheduled (effective from a later day), effective or retired."""
        if self.state != VersionState.APPROVED:
            return self.state
        if self.effective_from is None:
            return "approved"
        if self.effective_from > today:
            return "scheduled"
        if self.retired_on is not None and self.retired_on <= today:
            return "retired"
        return "effective"

    @property
    def reading_label(self):
        """Whether people need to read this version, as the pages say it (READING_LABELS)."""
        return READING_LABELS[self.needs_reading]

    @property
    def download_name(self):
        """A generated name from the document's number and the version's label, never the file's
        own name: "SOP-CHEM-012-version-2.1.pdf"."""

        def safe(text):
            return "".join(c if c.isalnum() or c in "-_." else "-" for c in text)

        number = safe(self.document.number) or "document"
        return f"{number}-version-{safe(self.label)}.{self.extension}"


READING_LABELS = {
    True: "People need to read it",
    False: "No new reading needed",
    None: "Not recorded: uploaded before this was asked",
}


STATUS_LABELS = {
    "draft": "Draft",
    "in_review": "In review",
    "withdrawn": "Withdrawn",
    "approved": "Approved",
    "scheduled": "Approved, effective later",
    "effective": "Effective",
    "retired": "Retired",
}


class Review(models.Model):
    """One periodic review of the version of a document in effect on the day it was signed, by an
    approver of the document's type (services.review_version): the outcome, a note and the
    sign-off with the meaning Reviewed. Written once: the database refuses to change or delete it
    and accepts only a review of a version of its document in effect that day, signed for that
    version as reviewed with the same outcome (migration 0002)."""

    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="reviews")
    version = models.ForeignKey(Version, on_delete=models.PROTECT, related_name="reviews")
    outcome = models.CharField(max_length=20, choices=ReviewOutcome.choices)
    note = models.TextField(blank=True, max_length=2000)
    # The laboratory's day the review was decided on (the deployment's calendar): the version
    # reviewed was in effect that day, and a review that found no change needed moves the next
    # review from it.
    reviewed_on = models.DateField()
    sign_off = models.OneToOneField("core.SignOff", on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["document", "pk"]
        verbose_name = "document review"
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome__in=ReviewOutcome.values), name="document_review_outcome"
            ),
            models.CheckConstraint(
                condition=Q(outcome=ReviewOutcome.NO_CHANGE) | ~Q(note=""),
                name="document_review_revision_noted",
            ),
        ]
        indexes = [
            models.Index(fields=["version", "outcome", "reviewed_on"], name="document_review_ver")
        ]

    def __str__(self):
        return f"Review {self.pk}"


# A character that is not white space as Python's str.isspace() counts it (what the services strip
# from a reason), spelled out: PostgreSQL's [:space:] class depends on the database's locale.
NOT_BLANK = r"[^\t\n\v\f\r\x1c-\x1f \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]"
# The roles a document can be assigned for reading to (ReadingAssignment.role), as the account
# administration names them.
READING_ROLE_CHOICES = [(role, ROLE_LABELS[role]) for role in ROLES]


class ReadingAssignment(models.Model):
    """A document assigned for reading to one person, one team (its members as they stand) or one
    laboratory role (the people given it as they stand): added by a supervisor and removed with a
    reason, never deleted and otherwise never changed (migrations 0004 and 0005). Who is asked to
    read each version follows from these (documents.reading)."""

    document = models.ForeignKey(
        Document, on_delete=models.PROTECT, related_name="reading_assignments"
    )
    person = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    team = models.ForeignKey(
        "teams.Team", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A laboratory role (accounts.roles.ROLES), by its fixed name; "" when a person or a team is
    # named. The database default is for an instance of the previous release still serving during
    # an upgrade, which does not write the column.
    role = models.CharField(
        max_length=20, blank=True, default="", db_default="", choices=READING_ROLE_CHOICES
    )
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
        ordering = ["document", "pk"]
        verbose_name = "reading assignment"
        constraints = [
            models.CheckConstraint(
                condition=Q(person__isnull=False, team__isnull=True, role="")
                | Q(person__isnull=True, team__isnull=False, role="")
                | Q(person__isnull=True, team__isnull=True, role__in=ROLES),
                name="document_reading_one_target",
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(
                    removed_at__isnull=False,
                    removed_by__isnull=False,
                    removal_reason__regex=NOT_BLANK,
                ),
                name="document_reading_removal_complete",
            ),
            models.UniqueConstraint(
                fields=["document", "person"],
                condition=Q(removed_at__isnull=True, person__isnull=False),
                name="document_reading_person_once",
                violation_error_message="This person is already assigned.",
            ),
            models.UniqueConstraint(
                fields=["document", "team"],
                condition=Q(removed_at__isnull=True, team__isnull=False),
                name="document_reading_team_once",
                violation_error_message="This team is already assigned.",
            ),
            models.UniqueConstraint(
                fields=["document", "role"],
                condition=Q(removed_at__isnull=True) & ~Q(role=""),
                name="document_reading_role_once",
                violation_error_message="This role is already assigned.",
            ),
        ]

    def __str__(self):
        return f"Reading assignment {self.pk}"


class ReadingRequest(models.Model):
    """One person asked to read one version of a document, from the laboratory's day `asked_on`:
    the day the version takes effect, or the day the person was assigned after that. Acknowledged
    once, by that person, with a sign-off (meaning Acknowledged) of the version as shown. Never
    deleted or otherwise changed (migration 0004). A request not acknowledged lapses, and stays on
    record, when its version is no longer in effect (Version.retired_on)."""

    version = models.ForeignKey(Version, on_delete=models.PROTECT, related_name="reading_requests")
    person = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    asked_on = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    sign_off = models.OneToOneField(
        "core.SignOff", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["version", "pk"]
        verbose_name = "reading request"
        constraints = [
            models.UniqueConstraint(
                fields=["version", "person"], name="document_reading_request_once"
            ),
            models.CheckConstraint(
                condition=Q(acknowledged_at__isnull=True, sign_off__isnull=True)
                | Q(acknowledged_at__isnull=False, sign_off__isnull=False),
                name="document_reading_request_signed",
            ),
        ]
        indexes = [
            models.Index(fields=["person", "version"], name="document_reading_person"),
        ]

    def __str__(self):
        return f"Reading request {self.pk}"


class VersionFile(models.Model):
    version = models.OneToOneField(
        Version, primary_key=True, on_delete=models.PROTECT, related_name="file"
    )
    data = models.BinaryField()

    def __str__(self):
        return f"Bytes of document version {self.version_id}"


# Register the change control models in this application.
from .changes import models as change_models  # noqa: E402, F401
