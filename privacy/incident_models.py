"""The scope of an incident is permanent. Each change adds a full revision."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Incident(models.Model):
    ticket = models.ForeignKey(
        "desk.ServiceRequest", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    @property
    def number(self):
        return f"INC-{self.pk:06d}"

    def __str__(self):
        return self.number


FACTORS = ("information", "recipient", "acquisition", "risk_reduction")
NOTICE_DATES = ("individuals_on", "secretary_on", "media_on")


class IncidentRevision(models.Model):
    incident = models.ForeignKey(Incident, on_delete=models.PROTECT, related_name="revisions")
    revision = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500, blank=True)

    description = models.CharField("what happened", max_length=2000)
    discovered_on = models.DateField("date discovered")
    discovery = models.CharField("how it was discovered", max_length=1000)
    containment = models.CharField(max_length=1000, blank=True)
    contained_on = models.DateField("date contained", null=True, blank=True)
    mitigation = models.CharField(max_length=1000, blank=True)
    mitigated_on = models.DateField("date mitigated", null=True, blank=True)
    outcome = models.CharField(max_length=1000, blank=True)

    information = models.CharField(
        "nature and extent of the information",
        max_length=1000,
        blank=True,
        help_text="Include the kinds of identifiers and the likelihood of re-identification.",
    )
    recipient = models.CharField("unauthorized user or recipient", max_length=1000, blank=True)
    acquisition = models.CharField(
        "whether anyone acquired or viewed the information", max_length=1000, blank=True
    )
    risk_reduction = models.CharField("how far the risk was reduced", max_length=1000, blank=True)
    conclusion = models.CharField(
        max_length=1000,
        blank=True,
        help_text=(
            "Complete all four factors for a conclusion. Your name and the time of saving "
            "go with a new or changed assessment."
        ),
    )
    assessed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    assessed_at = models.DateTimeField(null=True, blank=True)

    individuals_on = models.DateField("individuals", null=True, blank=True)
    secretary_on = models.DateField("HHS Secretary", null=True, blank=True)
    media_on = models.DateField("media", null=True, blank=True)
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    capa = models.ForeignKey(
        "nonconformance.Capa", on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        ordering = ["incident_id", "revision"]
        constraints = [
            models.UniqueConstraint(
                fields=["incident", "revision"], name="privacy_incident_revision"
            ),
            models.CheckConstraint(
                condition=Q(revision=1, reason="") | (Q(revision__gt=1) & ~Q(reason="")),
                name="privacy_incident_reason",
            ),
            models.CheckConstraint(
                condition=Q(nonconformance=None) | Q(capa=None), name="privacy_incident_quality"
            ),
            models.CheckConstraint(
                condition=Q(conclusion="", assessed_at=None, assessed_by=None)
                | (
                    Q(assessed_by__isnull=False, assessed_at__isnull=False)
                    & ~Q(conclusion="")
                    & ~Q(information="")
                    & ~Q(recipient="")
                    & ~Q(acquisition="")
                    & ~Q(risk_reduction="")
                ),
                name="privacy_incident_assessment",
            ),
        ]

    def clean(self):
        errors = {}
        today = timezone.localdate()
        if self.discovered_on and self.discovered_on > today:
            errors["discovered_on"] = "Enter a discovery date no later than today."
        for text, day in (("containment", "contained_on"), ("mitigation", "mitigated_on")):
            if bool(getattr(self, text)) != bool(getattr(self, day)):
                errors[text if getattr(self, day) else day] = f"Record both {text} and its date."
        for name in ("contained_on", "mitigated_on", *NOTICE_DATES):
            value = getattr(self, name)
            if value and self.discovered_on and not self.discovered_on <= value <= today:
                errors[name] = "Enter a date from discovery through today."
        if self.conclusion:
            for name in FACTORS:
                if not getattr(self, name):
                    errors[name] = "Complete this assessment factor before recording a conclusion."
        if errors:
            raise ValidationError(errors)


class IncidentRecord(models.Model):
    """A system, or a specific non-person record carried by this incident's ticket."""

    revision = models.ForeignKey(IncidentRevision, on_delete=models.PROTECT, related_name="records")
    system = models.ForeignKey(
        "links.ExternalSystem", on_delete=models.PROTECT, null=True, related_name="+"
    )
    attachment = models.ForeignKey(
        "links.LinkAttachment", on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(system=None, attachment__isnull=False)
                | Q(system__isnull=False, attachment=None),
                name="privacy_incident_one_reference",
            ),
            models.UniqueConstraint(fields=["revision", "system"], name="privacy_incident_system"),
            models.UniqueConstraint(
                fields=["revision", "attachment"], name="privacy_incident_attachment"
            ),
        ]
