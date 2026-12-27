import functools
import operator
import uuid

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.validators import URLValidator
from django.db import models
from django.db.models.functions import Now

from attachments.limits import CEILING_BYTES
from locations.models import INITIAL_LABORATORY_ID

from .addresses import PostalAddress
from .request_logging import current_request_id

MAX_LOGO_BYTES = 512 * 1024


class LabLogoManager(models.Manager):
    """Default queries never load the image bytes; use `with_image()` to serve or render one."""

    def get_queryset(self):
        return super().get_queryset().defer("image")

    def with_image(self):
        return super().get_queryset()


class LabLogo(models.Model):
    """An image the laboratory uploaded as its logo, kept once per distinct file.

    Rows are never changed or deleted (database trigger), so the profile history can name each
    logo by content hash and still show it. core.lab_profile validates and stores uploads.
    """

    sha256 = models.CharField(max_length=64, unique=True)
    image = models.BinaryField()
    content_type = models.CharField(max_length=20)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()
    filename = models.CharField(max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    objects = LabLogoManager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(size__gt=0, size__lte=MAX_LOGO_BYTES), name="lab_logo_size"
            )
        ]


class Lab(PostalAddress):
    """Deployment name, time zone, retention policy and staff menu defaults.

    Address, contact details and logo remain for upgrades. The current profile belongs to
    the performing laboratory.
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    name = models.CharField(max_length=160)
    timezone = models.CharField(max_length=64, default="America/New_York")
    record_retention_statement = models.TextField(
        blank=True,
        max_length=8000,
        help_text="Laboratory-entered electronic record-retention policy; no automatic deletion.",
    )
    record_retention_revision = models.PositiveIntegerField(default=1)
    menu_defaults = models.JSONField(default=dict, db_default={}, blank=True)
    menu_revision = models.PositiveIntegerField(default=1, db_default=1)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    website = models.CharField(
        max_length=200,
        blank=True,
        validators=[URLValidator(schemes=["http", "https"])],
    )
    logo = models.ForeignKey(
        LabLogo, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="single_lab")]


class LabCertificateFileManager(models.Manager):
    """Profile and history reads use metadata only. Downloads explicitly include the bytes."""

    def get_queryset(self):
        return super().get_queryset().defer("data")


class LabCertificateFile(models.Model):
    """An immutable upload retained after replacement or removal of the listing."""

    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory", on_delete=models.PROTECT, related_name="+"
    )
    extension = models.CharField(max_length=8)
    content_type = models.CharField(max_length=100)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    data = models.BinaryField()
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    objects = LabCertificateFileManager()

    class Meta:
        base_manager_name = "objects"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(size__gt=0, size__lte=CEILING_BYTES),
                name="lab_certificate_file_size",
            )
        ]


class LabCertificate(models.Model):
    """A certificate, licence or accreditation as the laboratory records it.

    Staff quote these identifiers to clients. The application checks nothing against a
    certificate and makes no certification or accreditation claim. core.lab_profile holds who
    may change one.
    """

    class Kind(models.TextChoices):
        CERTIFICATE = "certificate", "Certificate"
        LICENCE = "licence", "Licence"
        ACCREDITATION = "accreditation", "Accreditation"

    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        on_delete=models.PROTECT,
        related_name="certificates",
        default=INITIAL_LABORATORY_ID,
        db_default=INITIAL_LABORATORY_ID,
    )
    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.CERTIFICATE, db_default=Kind.CERTIFICATE
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    evidence = models.ForeignKey(
        LabCertificateFile, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    authority = models.CharField("Issuing authority", max_length=160)
    program = models.CharField("Program or scope", max_length=160, blank=True)
    number = models.CharField("Certificate or laboratory ID", max_length=80)
    valid_from = models.DateField(null=True, blank=True)
    valid_until = models.DateField(null=True, blank=True)
    position = models.PositiveSmallIntegerField("List position", default=0)

    class Meta:
        ordering = ["position", "authority", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(valid_from__isnull=True)
                | models.Q(valid_until__isnull=True)
                | models.Q(valid_until__gte=models.F("valid_from")),
                name="lab_certificate_valid_range",
                violation_error_message="Valid until cannot be earlier than Valid from.",
            )
        ]

    def __str__(self):
        return f"{self.authority} {self.number}"


class LabContact(models.Model):
    """A person or office the laboratory names for one responsibility, as the laboratory records
    it: its security contact and its privacy contact (core.lab_profile).

    The application checks nothing against a contact and designates no one. A row is written the
    first time an administrator saves that contact, never by a migration, so an empty database
    stays empty (core.demo). `revision` is the stale-edit check of the contact's form.
    """

    class Kind(models.TextChoices):
        SECURITY = "security", "Security contact"
        PRIVACY = "privacy", "Privacy contact"
        # Named for the record (controlled documents show it); like the other contacts, nothing
        # is checked against it and it gives no account any right.
        DIRECTOR = "director", "Laboratory director"

    laboratory = models.ForeignKey(
        "locations.PerformingLaboratory",
        on_delete=models.PROTECT,
        related_name="contacts",
        default=INITIAL_LABORATORY_ID,
        db_default=INITIAL_LABORATORY_ID,
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    name = models.CharField("Name or office", max_length=160, blank=True)
    title = models.CharField("Title or role", max_length=160, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["laboratory", "kind"], name="lab_contact_kind_unique"),
            models.CheckConstraint(
                condition=models.Q(name__gt="") | models.Q(title="", email="", phone=""),
                name="lab_contact_named",
                violation_error_message="Give the name of the person or office.",
            ),
        ]

    def __str__(self):
        return self.get_kind_display()

    @property
    def is_recorded(self):
        return bool(self.name)


class LabModule(models.Model):
    """Whether one optional module is in use (core.modules). A module without a row is off: rows
    are written the first time an administrator switches it, never by a migration, so an empty
    database stays empty (core.demo)."""

    key = models.CharField(max_length=40, unique=True)
    is_enabled = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.key


class SessionLimit(models.Model):
    """How long a session of one kind of account may last, as the laboratory sets it within fixed
    bounds (core.session_limits; accounts.sessions applies it). An audience without a row has the
    starting values: rows are written the first time an administrator saves that audience's
    limits, never by a migration, so an empty database stays empty (core.demo). `revision` is the
    stale-edit check of the form."""

    class Audience(models.TextChoices):
        STAFF = "staff", "Staff"
        PORTAL = "portal", "Client portal"

    audience = models.CharField(max_length=20, choices=Audience.choices, unique=True)
    inactivity_minutes = models.PositiveSmallIntegerField("Sign out after no activity for")
    maximum_hours = models.PositiveSmallIntegerField("Longest session")
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(inactivity_minutes__gte=5, inactivity_minutes__lte=60),
                name="session_limit_inactivity_bounds",
                violation_error_message="Choose from 5 to 60 minutes.",
            ),
            models.CheckConstraint(
                condition=models.Q(maximum_hours__gte=1, maximum_hours__lte=24),
                name="session_limit_maximum_bounds",
                violation_error_message="Choose from 1 to 24 hours.",
            ),
        ]

    def __str__(self):
        return self.get_audience_display()


class SecondFactorRule(models.Model):
    """Which accounts the laboratory requires to have a second sign-in factor (core.second_factor;
    accounts.enrolment applies it at sign-in). One row, written the first time an administrator
    saves the rule, never by a migration, so an empty database stays empty (core.demo); until then
    nothing is required. `revision` is the stale-edit check of the form."""

    # Every account that is not a client portal account.
    staff = models.BooleanField("Every staff account", default=False)
    # Staff accounts holding any of these roles (accounts.roles.ROLES), as the application counts
    # them: the admin role does the work of the others, so it is covered by any of them.
    roles = ArrayField(
        models.CharField(max_length=40),
        verbose_name="Staff with these roles",
        default=list,
        blank=True,
    )
    patient_information = models.BooleanField(
        "Staff who can view patient information", default=False
    )
    admin_console = models.BooleanField("Accounts that can open the admin console", default=False)
    portal = models.BooleanField("Client portal accounts", default=False)
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="second_factor_rule_single"),
        ]

    def __str__(self):
        return "Second sign-in factor"


class RevealConfirmationRule(models.Model):
    """Whether staff confirm it is them before the first reveal of patient information in a
    session (core.reveal_confirmation applies it to every reveal). One row, written the first time
    an administrator saves the rule, never by a migration, so an empty database stays empty
    (core.demo); until then nothing is asked. `revision` is the stale-edit check of the form."""

    first_reveal = models.BooleanField(
        "Confirm it is you before the first reveal in a session", default=False
    )
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1), name="reveal_confirmation_rule_single"
            ),
        ]

    def __str__(self):
        return "Confirmation before revealing patient information"


class DashboardSettings(models.Model):
    """The waiting and complaint age thresholds for dashboards (core.dashboards).
    One row, written the first time an administrator saves the settings, never by a migration,
    so an empty database stays empty (core.demo). Until then each setting has its starting
    value. `revision` is the stale-edit check of the form."""

    waiting_on_client_days = models.PositiveSmallIntegerField(
        "Waiting on the client too long after", default=7
    )
    complaint_days = models.PositiveSmallIntegerField(
        "Complaint without a decision after", default=5, db_default=5
    )
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "dashboard settings"
        verbose_name_plural = "dashboard settings"
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="dashboard_settings_single"),
            models.CheckConstraint(
                condition=models.Q(waiting_on_client_days__gte=1, waiting_on_client_days__lte=90),
                name="dashboard_settings_waiting_bounds",
                violation_error_message="Choose from 1 to 90 days.",
            ),
            models.CheckConstraint(
                condition=models.Q(complaint_days__gte=1, complaint_days__lte=60),
                name="dashboard_settings_complaint_bounds",
                violation_error_message="Choose from 1 to 60 days.",
            ),
        ]

    def __str__(self):
        return "Dashboard settings"


class AuditEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    occurred_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=80)
    object_type = models.CharField(max_length=100)
    object_id = models.CharField(max_length=64)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    # The server-generated ID of the request the change was made in (core.request_logging), as its
    # access-log line and X-Request-ID header carry it; blank outside a request (scheduled jobs,
    # commands) and for events recorded before this column existed. The database default lets a
    # release still running while the migration applies go on inserting events.
    request_ref = models.CharField(
        "request ID", max_length=32, blank=True, default=current_request_id, db_default=""
    )

    class Meta:
        ordering = ["occurred_at", "id"]
        indexes = [
            models.Index(fields=["object_type", "object_id", "occurred_at"]),
            # Every change, newest first: the audit review workspace (audit_review).
            models.Index(fields=["-occurred_at"], name="audit_event_recent"),
        ]


class AccessKind(models.TextChoices):
    """What an access record says was read (AccessRecord.kind)."""

    TICKET = "ticket", "Opened the ticket"
    HISTORY = "history", "Opened the audit history"
    ACCESS = "access", "Opened who opened it"
    FORM_DETAILS = "form_details", "Opened the form details"
    FILE = "file", "Downloaded a file"
    PATIENT_ANSWER = "patient_answer", "Shown a patient-marked answer"
    TIMELINE = "timeline", "Shown on the organization's timeline"
    PERSON_KEY = "person_key", "Shown a person-level key"
    COMPLAINT = "complaint", "Opened a complaint form"
    REPEAT = "repeat", "Answers copied with Request again"


# What an access record's object is for each kind (AccessRecord.object_type): every other kind is
# about the ticket's own page and names no object.
ACCESS_OBJECTS = {
    AccessKind.FILE: "attachments.attachment",
    AccessKind.PATIENT_ANSWER: "request_forms.fieldvalue",
    AccessKind.PERSON_KEY: "links.linkattachment",
}


class AccessCapacity(models.TextChoices):
    """In which capacity an account read (AccessRecord.capacity), as desk.models.AuthorCapacity:
    decided from the account as it was read for the page."""

    LABORATORY = "laboratory", "Laboratory staff"
    CLIENT = "client", "Client portal"


class AccessRecord(models.Model):
    """One sensitive read (core.access): a staff or portal account opened a ticket, its audit
    history, who opened it or its form details, downloaded a file, was shown a patient-marked
    answer or a person-level key, or was shown the ticket's entries on its client organization's
    timeline. Who, when, in which capacity, which record, the request ID and, for a restricted
    ticket opened by emergency access, which use; never what was shown.

    History, kept apart from the change history (AuditEvent) so that a record's changes stay
    readable: the database refuses to change or delete a row (migration 0009); reset_demo empties
    the table with TRUNCATE, which row triggers do not see."""

    Kind = AccessKind
    Capacity = AccessCapacity

    id = models.BigAutoField(primary_key=True)
    # By the database's clock, when the record is written, just after the page was drawn.
    occurred_at = models.DateTimeField(db_default=Now())
    # The account, by id. Not a constraint in the database, as for the sign-in history: a record
    # outlives its account, and nothing about writing one waits for the account's row. Read
    # records by account_id; a join leaves out those of an account deleted by other means.
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        db_index=False,  # access_record_account leads with it
        related_name="+",
    )
    capacity = models.CharField(max_length=12, choices=Capacity.choices)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    # The ticket read, by id (core depends on no other application). Every kind is about a ticket.
    ticket_id = models.BigIntegerField()
    # What on the ticket, for a file, an answer or a person-level link (ACCESS_OBJECTS); blank
    # for every other kind.
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    request_ref = models.CharField("request ID", max_length=32, blank=True)
    # The use of emergency access (desk.models.EmergencyAccess, by id) by which a staff account
    # opened the ticket, when it opened a restricted ticket that way; null for every other read.
    emergency_use_id = models.BigIntegerField(null=True, blank=True)
    # The approved connection that received the answer. Browser reads leave this blank.
    assistant_connection_id = models.BigIntegerField(null=True, blank=True)

    class Meta:
        # Written only by core.access: no model permission to grant, and no admin.
        default_permissions = ()
        indexes = [
            models.Index(fields=["ticket_id", "-occurred_at"], name="access_record_ticket"),
            models.Index(fields=["account", "-occurred_at"], name="access_record_account"),
            # Every record, newest first: the audit review workspace (audit_review).
            models.Index(fields=["-occurred_at"], name="access_record_recent"),
            # What one use of emergency access opened (audit_review.emergency).
            models.Index(
                fields=["emergency_use_id", "occurred_at"],
                condition=models.Q(emergency_use_id__isnull=False),
                name="access_record_emergency",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=AccessKind.values), name="access_record_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(capacity__in=AccessCapacity.values),
                name="access_record_capacity",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    ~models.Q(kind__in=list(ACCESS_OBJECTS)), object_type="", object_id=""
                )
                | functools.reduce(
                    operator.or_,
                    (
                        models.Q(kind=kind, object_type=object_type) & ~models.Q(object_id="")
                        for kind, object_type in ACCESS_OBJECTS.items()
                    ),
                ),
                name="access_record_object",
            ),
            # Only laboratory staff use emergency access.
            models.CheckConstraint(
                condition=models.Q(emergency_use_id__isnull=True)
                | models.Q(capacity=AccessCapacity.LABORATORY),
                name="access_record_emergency_staff",
            ),
            models.CheckConstraint(
                condition=models.Q(assistant_connection_id__isnull=True)
                | (
                    models.Q(emergency_use_id__isnull=True)
                    & (
                        models.Q(kind=AccessKind.TICKET)
                        | models.Q(
                            capacity=AccessCapacity.LABORATORY,
                            kind__in=[AccessKind.PATIENT_ANSWER, AccessKind.PERSON_KEY],
                        )
                    )
                ),
                name="access_record_assistant_scope",
            ),
        ]

    def __str__(self):
        return f"account {self.account_id} {self.kind} ticket {self.ticket_id}"


class Announcement(models.Model):
    """A notice the laboratory posts on the sign-in page, for its staff or for client users.

    core.announcements holds who may post one, who sees it and when it counts as showing.
    """

    class Tone(models.TextChoices):
        INFO = "info", "Notice"
        WARNING = "warning", "Important"

    title = models.CharField(max_length=120)
    body = models.TextField(max_length=2000)
    tone = models.CharField(max_length=10, choices=Tone.choices, default=Tone.INFO)
    show_on_sign_in = models.BooleanField(default=False)
    show_to_staff = models.BooleanField(default=False)
    show_to_clients = models.BooleanField(default=False)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-starts_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(show_on_sign_in=True)
                | models.Q(show_to_staff=True)
                | models.Q(show_to_clients=True),
                name="announcement_has_audience",
                violation_error_message="Choose at least one place to show this announcement.",
            ),
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gt=models.F("starts_at")),
                name="announcement_ends_after_start",
                violation_error_message="Show until must be later than Show from.",
            ),
        ]

    def __str__(self):
        return self.title


class UserPreference(models.Model):
    """One presentation setting of one user (core.preferences): a grid's columns, its page size
    and sort, the sidebar's state. Kept on the server, because lab workstations are shared."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="preferences"
    )
    key = models.CharField(max_length=120)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="unique_user_preference")
        ]

    def __str__(self):
        return f"{self.user} {self.key}"


DEFAULT_INDEPENDENT = (
    "document_approval",
    "capa_plan",
    "capa_closing",
    "capa_verification",
    "audit_report",
)


def default_independent_kinds():
    return list(DEFAULT_INDEPENDENT)


class SigningPolicy(models.Model):
    """Lab-wide requirements for signatures, separate from sign-in and confirmation."""

    require_totp = models.BooleanField(default=False)
    failure_limit = models.PositiveSmallIntegerField(default=5)
    refusal_minutes = models.PositiveSmallIntegerField(default=15)
    independent_kinds = ArrayField(
        models.CharField(max_length=40), default=default_independent_kinds, blank=True
    )
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="signing_policy_single"),
            models.CheckConstraint(
                condition=models.Q(failure_limit__range=(1, 100), refusal_minutes__range=(1, 1440)),
                name="signing_policy_limits",
            ),
        ]

    def __str__(self):
        return "Signing policy"


class SigningAttempts(models.Model):
    """One mutable counter per account. Each refusal also has two permanent history entries."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True, related_name="+"
    )
    failures = models.PositiveIntegerField(default=0)
    refused_until = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        verbose_name_plural = "signing attempts"


class SignOffMeaning(models.TextChoices):
    """What a sign-off means (core.signoffs). Approved: the signer approves what was signed for
    use. Reviewed: the signer reviewed it. Acknowledged: the signer read it."""

    APPROVED = "approved", "Approved"
    REVIEWED = "reviewed", "Reviewed"
    ACKNOWLEDGED = "acknowledged", "Acknowledged"
    VERIFIED = "verified", "Verified"
    REJECTED = "rejected", "Rejected"


class SignOff(models.Model):
    """One person's signature on one record (core.signoffs): who signed, by name, username and the
    roles they held as they stood when they signed, what the signature means, when, and exactly
    what was signed (`content`, the bytes of a JSON document, which names the record) with its
    SHA-256 checksum. The second format records the signing evidence. Written once: the database
    refuses to change or delete a row (migration 0012). reset_demo empties the table with
    TRUNCATE, which row triggers do not see.

    The record signed is named by its kind (`record_type`, an app label and model name) and its
    id, with no foreign key: a sign-off outlives nothing it names, since nothing it names is
    deleted, and one table serves every module that asks for a signature."""

    Meaning = SignOffMeaning

    id = models.BigAutoField(primary_key=True)
    record_type = models.CharField(max_length=60)
    record_id = models.BigIntegerField()
    meaning = models.CharField(max_length=20, choices=SignOffMeaning.choices)
    # Database defaults let older processes finish a version-one write during rollout.
    version = models.PositiveSmallIntegerField(default=1, db_default=1)
    kind = models.CharField(max_length=40, blank=True, default="", db_default="")
    factors = ArrayField(models.CharField(max_length=20), blank=True, default=list, db_default=[])
    session_factor = models.CharField(max_length=20, blank=True, default="", db_default="")
    record_revision = models.PositiveBigIntegerField(null=True, blank=True)
    policy_revision = models.PositiveIntegerField(null=True, blank=True)
    origin = models.CharField(max_length=16, blank=True, default="", db_default="")
    # The signer, by id as for access records: a record outlives its account. Its name, username
    # and roles are kept as they stood when it signed: they are part of what was signed.
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    signer_name = models.TextField()
    signer_username = models.CharField(max_length=150)
    signer_roles = models.CharField(max_length=200)
    # By the application's clock, as change events are timed.
    signed_at = models.DateTimeField()
    # Exactly what was signed: the record's facts and the sign-off itself, as JSON with sorted
    # keys and no spaces (core.signoffs.signed_content).
    content = models.TextField()
    checksum = models.CharField("SHA-256 checksum", max_length=64)
    request_ref = models.CharField("request ID", max_length=32, blank=True)

    class Meta:
        # Written only by core.signoffs: no model permission to grant, and no admin.
        default_permissions = ()
        verbose_name = "sign-off"
        indexes = [
            models.Index(fields=["record_type", "record_id", "signed_at"], name="sign_off_record")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(meaning__in=SignOffMeaning.values), name="sign_off_meaning"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    version=1,
                    kind="",
                    factors=[],
                    session_factor="",
                    record_revision=None,
                    policy_revision=None,
                    origin="",
                    meaning__in=["approved", "reviewed", "acknowledged"],
                )
                | (
                    models.Q(
                        version=2, record_revision__isnull=False, policy_revision__isnull=False
                    )
                    & ~models.Q(kind="")
                    & (
                        models.Q(origin="internal", factors=[], session_factor="")
                        | models.Q(
                            origin="web",
                            factors__in=[
                                ["username", "password"],
                                ["username", "password", "totp"],
                            ],
                        )
                    )
                ),
                name="sign_off_format",
            ),
            models.CheckConstraint(
                condition=models.Q(checksum__regex=r"^[0-9a-f]{64}$"), name="sign_off_checksum"
            ),
        ]

    def __str__(self):
        return f"{self.get_meaning_display()} by account {self.signed_by_id}"


class RecordRevision(models.Model):
    """One aggregate change under the owning service's lock.

    Event IDs preserve emission order, independent of UUID order or timestamp ties.
    A baseline precedes the first indexed edit of an older record or a gap. A missing
    baseline on the first revision denotes creation. Delta values are [before, after]
    pairs of display strings, with JSON null reserved for absent fields.
    """

    id = models.BigAutoField(primary_key=True)
    family = models.CharField(max_length=40)
    record_id = models.PositiveBigIntegerField()
    number = models.PositiveBigIntegerField()
    event_ids = ArrayField(models.UUIDField())
    signature_ids = ArrayField(models.PositiveBigIntegerField(), default=list)
    actor_name = models.TextField()
    reason = models.TextField(blank=True)
    baseline = models.JSONField(null=True)
    delta = models.JSONField()
    fingerprint = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["family", "record_id", "number"], name="record_revision_number"
            ),
            models.CheckConstraint(
                condition=models.Q(number__gt=0, event_ids__len__gt=0),
                name="record_revision_event",
            ),
            models.CheckConstraint(
                condition=models.Q(number=1, baseline__isnull=True) | models.Q(reason__regex=r"\S"),
                name="record_revision_reason",
            ),
        ]


class ChangeReason(models.Model):
    """Reusable wording. Retiring a choice never rewrites an earlier decision."""

    text = models.CharField(max_length=200, unique=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    def __str__(self):
        return self.text


class DataEncryptionState(models.Model):
    """A deployment check value. No key material is stored in the database."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    check_value = models.TextField(editable=False)
    activated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(pk=1), name="data_encryption_singleton")
        ]


class AuditSeal(models.Model):
    """One immutable batch of history, linked to its predecessor (core.audit_seals)."""

    number = models.PositiveBigIntegerField(primary_key=True)
    sealed_at = models.DateTimeField()
    record_count = models.PositiveIntegerField()
    records_hash = models.CharField(max_length=64)
    previous_hash = models.CharField(max_length=64)
    seal_hash = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=models.Q(number__gte=1, record_count__gte=1),
                name="audit_seal_nonempty",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    records_hash__regex=r"^[0-9a-f]{64}$",
                    previous_hash__regex=r"^[0-9a-f]{64}$",
                    seal_hash__regex=r"^[0-9a-f]{64}$",
                ),
                name="audit_seal_hashes",
            ),
        ]


class AuditSealMember(models.Model):
    """Batch membership is explicit. Neither IDs nor timestamps follow commit order.

    Exactly one history reference per member. No foreign-key locks on the source histories.
    Verification checks that every referenced row is still there.
    """

    seal = models.ForeignKey(AuditSeal, on_delete=models.PROTECT, related_name="+")
    change = models.OneToOneField(
        AuditEvent, on_delete=models.DO_NOTHING, related_name="+", null=True, db_constraint=False
    )
    access = models.OneToOneField(
        AccessRecord, on_delete=models.DO_NOTHING, related_name="+", null=True, db_constraint=False
    )
    sign_in = models.OneToOneField(
        "accounts.SignInEvent",
        on_delete=models.DO_NOTHING,
        related_name="+",
        null=True,
        db_constraint=False,
    )
    sign_off = models.OneToOneField(
        SignOff, on_delete=models.DO_NOTHING, related_name="+", null=True, db_constraint=False
    )

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=models.Q(change__isnull=False, access=None, sign_in=None, sign_off=None)
                | models.Q(change=None, access__isnull=False, sign_in=None, sign_off=None)
                | models.Q(change=None, access=None, sign_in__isnull=False, sign_off=None)
                | models.Q(change=None, access=None, sign_in=None, sign_off__isnull=False),
                name="audit_member_one_record",
            )
        ]
