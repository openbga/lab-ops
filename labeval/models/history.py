"""Changes, their assessment, links and periodic reviews of a registered system."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class _Recorded(models.Model):
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        ordering = ["-pk"]


class ChangeNotice(_Recorded):
    system = models.ForeignKey("SoftwareSystem", on_delete=models.PROTECT, related_name="notices")
    changes = models.TextField(max_length=2000)
    effect = models.TextField(max_length=2000)
    supplier_release = models.BooleanField(default=False)

    class Meta(_Recorded.Meta):
        constraints = [
            models.CheckConstraint(
                condition=~Q(changes="") & ~Q(effect=""), name="eval_notice_complete"
            )
        ]


class ChangeDecision(_Recorded):
    notice = models.OneToOneField(ChangeNotice, on_delete=models.PROTECT, related_name="decision")
    reason = models.TextField(max_length=2000)
    # A decision without a new version records why no validation is needed.
    version = models.OneToOneField(
        "SoftwareVersion", on_delete=models.PROTECT, null=True, related_name="change_decision"
    )

    class Meta(_Recorded.Meta):
        constraints = [models.CheckConstraint(condition=~Q(reason=""), name="eval_change_reason")]


class SystemLink(_Recorded):
    system = models.ForeignKey("SoftwareSystem", on_delete=models.PROTECT, related_name="links")
    nonconformance = models.ForeignKey(
        "nonconformance.Nonconformance", on_delete=models.PROTECT, related_name="+"
    )
    # The link retains its own number even while the nonconformance module is off.
    number = models.CharField(max_length=20)
    note = models.TextField(max_length=2000)

    class Meta(_Recorded.Meta):
        constraints = [
            models.CheckConstraint(condition=~Q(number="") & ~Q(note=""), name="eval_link_complete")
        ]


class LinkRemoval(_Recorded):
    link = models.OneToOneField(SystemLink, on_delete=models.PROTECT, related_name="removal")
    reason = models.TextField(max_length=2000)

    class Meta(_Recorded.Meta):
        constraints = [models.CheckConstraint(condition=~Q(reason=""), name="eval_removal_reason")]


class SystemReview(models.Model):
    system = models.ForeignKey("SoftwareSystem", on_delete=models.PROTECT, related_name="reviews")
    sign_off = models.OneToOneField("core.SignOff", on_delete=models.PROTECT, related_name="+")
    signed_on = models.DateField()

    class Meta:
        ordering = ["-pk"]
