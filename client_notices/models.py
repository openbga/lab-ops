"""Posted notices and their original audience are append-only, including after withdrawal."""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, Q

from clients.models import OrganizationType


def notice_number(pk):
    return f"CN-{pk:06d}"


class Notice(models.Model):
    title = models.CharField(max_length=160)
    body = models.TextField(max_length=5000)
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    requires_acknowledgement = models.BooleanField(default=False)
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    posted_at = models.DateTimeField()
    # A signed review can authorize only one posting, even on concurrent submissions.
    preview_id = models.UUIDField(unique=True, editable=False)
    client_ids = ArrayField(models.PositiveBigIntegerField(), default=list, blank=True)
    site_ids = ArrayField(models.PositiveBigIntegerField(), default=list, blank=True)
    organization_types = ArrayField(
        models.CharField(max_length=20, choices=OrganizationType.choices), default=list, blank=True
    )
    target_labels = ArrayField(models.TextField())
    recipient_count = models.PositiveIntegerField()

    class Meta:
        ordering = ["-posted_at", "-pk"]
        constraints = [
            models.CheckConstraint(condition=Q(ends_on__gte=F("starts_on")), name="notice_dates"),
            models.CheckConstraint(
                condition=Q(recipient_count__gt=0), name="notice_has_recipients"
            ),
            models.CheckConstraint(
                condition=(
                    Q(client_ids__len__gt=0, site_ids=[], organization_types=[])
                    | Q(site_ids__len__gt=0, client_ids=[], organization_types=[])
                    | Q(organization_types__len__gt=0, site_ids=[], client_ids=[])
                ),
                name="notice_one_target_kind",
            ),
        ]

    @property
    def number(self):
        return notice_number(self.pk)

    def __str__(self):
        return self.number

    @property
    def status(self):
        from .selectors import today

        if hasattr(self, "withdrawal"):
            return "Withdrawn"
        day = today()
        if self.starts_on > day:
            return "Scheduled"
        if self.ends_on and self.ends_on < day:
            return "Expired"
        return "Active"


class Recipient(models.Model):
    notice = models.ForeignKey(Notice, on_delete=models.PROTECT, related_name="recipients")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT)
    # Only sites this account could read at publication. Empty for a whole organization.
    site_ids = ArrayField(models.PositiveBigIntegerField(), default=list, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["notice", "user"], name="notice_recipient_once")
        ]


class Acknowledgement(models.Model):
    recipient = models.OneToOneField(Recipient, on_delete=models.PROTECT)
    acknowledged_at = models.DateTimeField()


class Withdrawal(models.Model):
    notice = models.OneToOneField(Notice, on_delete=models.PROTECT)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField()
    reason = models.CharField(max_length=1000)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="notice_withdrawal_reason"
            )
        ]


from .delivery_models import Delivery  # noqa: E402, F401
from .follow_up_models import FollowUp  # noqa: E402, F401
