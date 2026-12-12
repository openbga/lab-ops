"""Private administrative records. Each request revision stands on its own."""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper

from .disclosure_models import Disclosure as Disclosure
from .incident_models import Incident as Incident
from .incident_models import IncidentRecord as IncidentRecord
from .incident_models import IncidentRevision as IncidentRevision


class RequestKind(models.TextChoices):
    ACCESS = "access", "Access to records"
    AMENDMENT = "amendment", "Amendment"
    RESTRICTION = "restriction", "Restriction"
    COMMUNICATION = "communication", "Confidential communication"
    ACCOUNTING = "accounting", "Accounting of disclosures"
    COMPLAINT = "complaint", "Privacy complaint"


class CheckKind(models.TextChoices):
    IDENTITY = "identity", "Identity"
    AUTHORITY = "authority", "Authority"


class CheckMethod(models.Model):
    kind = models.CharField(max_length=12, choices=CheckKind)
    name = models.CharField(max_length=120)
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["kind", "name", "pk"]
        constraints = [
            models.UniqueConstraint(
                F("kind"),
                Upper("name"),
                name="privacy_method_name",
                violation_error_message="This check method is already listed.",
            )
        ]

    def __str__(self):
        return self.name


class Recorded(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class MethodChange(Recorded):
    method = models.ForeignKey(CheckMethod, on_delete=models.PROTECT, related_name="changes")
    revision = models.PositiveIntegerField()
    is_active = models.BooleanField()
    reason = models.CharField(max_length=500)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["method", "revision"], name="privacy_method_revision"),
        ]


class RequestPeriod(Recorded):
    kind = models.CharField(max_length=18, choices=RequestKind)
    days = models.PositiveSmallIntegerField()
    revision = models.PositiveIntegerField()
    reason = models.CharField(max_length=500)

    class Meta:
        ordering = ["kind", "-revision"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "revision"], name="privacy_period_revision"),
            models.CheckConstraint(condition=Q(days__gte=1), name="privacy_positive_days"),
        ]


class RequestAction(models.TextChoices):
    REGISTER = "register", "Request registered"
    EXTEND = "extend", "Due date extended"
    DECIDE = "decide", "Decision recorded"
    NOTIFY = "notify", "Notification recorded"
    CORRECT = "correct", "Record corrected"


class PrivacyRequest(Recorded):
    ticket = models.ForeignKey("desk.ServiceRequest", on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    action = models.CharField(max_length=10, choices=RequestAction)
    reason = models.CharField(max_length=500, blank=True)
    kind = models.CharField(max_length=18, choices=RequestKind)
    received_on = models.DateField()
    days = models.PositiveSmallIntegerField()
    due_on = models.DateField()
    extended_to = models.DateField(null=True, blank=True)
    extension_reason = models.CharField(max_length=500, blank=True)
    decision = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    notified_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["due_on", "ticket_id"]
        constraints = [
            models.UniqueConstraint(fields=["ticket", "revision"], name="privacy_request_revision"),
            models.CheckConstraint(
                condition=Q(days__gte=1, due_on__gt=F("received_on")), name="privacy_request_period"
            ),
            models.CheckConstraint(
                condition=(
                    Q(extended_to__isnull=True, extension_reason="")
                    | (
                        Q(extended_to__isnull=False, due_on=F("extended_to"))
                        & ~Q(extension_reason="")
                    )
                ),
                name="privacy_extension_reason",
            ),
            models.CheckConstraint(
                condition=(
                    Q(decision="", decided_by=None, decided_at=None, notified_on=None)
                    | (~Q(decision="") & Q(decided_by__isnull=False, decided_at__isnull=False))
                ),
                name="privacy_request_decision",
            ),
            models.CheckConstraint(
                condition=~Q(action=RequestAction.CORRECT) | ~Q(reason=""),
                name="privacy_correction_reason",
            ),
        ]

    @property
    def original_due_on(self):
        return self.received_on + timedelta(days=self.days)


class Verification(Recorded):
    ticket = models.ForeignKey("desk.ServiceRequest", on_delete=models.PROTECT, related_name="+")
    contact = models.ForeignKey(
        "desk.RequestEntry", on_delete=models.PROTECT, related_name="+", blank=True, null=True
    )
    identity = models.ForeignKey(CheckMethod, on_delete=models.PROTECT, related_name="+")
    authority = models.ForeignKey(CheckMethod, on_delete=models.PROTECT, related_name="+")
    replaces = models.OneToOneField(
        "self", on_delete=models.PROTECT, related_name="replacement", null=True, blank=True
    )
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(replaces__isnull=True) | ~Q(reason=""),
                name="privacy_verification_reason",
            )
        ]
