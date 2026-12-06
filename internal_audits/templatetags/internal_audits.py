"""Display helpers for internal audit pages: the tones of includes/status.html for an audit's
status, a checklist answer and a finding's state (the one place this module maps states to
tones)."""

from django import template

register = template.Library()

STATUS_TONES = {
    "planned": "info",
    "in_progress": "progress",
    "reported": "warning",
    "closed": "neutral",
}
ANSWER_TONES = {
    "conforming": "success",
    "finding": "danger",
    "observation": "warning",
    "not_examined": "neutral",
}


@register.filter
def audit_status_tone(status):
    return STATUS_TONES.get(status, "neutral")


@register.filter
def answer_tone(answer):
    return ANSWER_TONES.get(answer, "neutral")


@register.filter
def finding_state(finding):
    """(label, tone) of a finding: withdrawn, closed, overdue or open."""
    if finding.withdrawn_at is not None:
        return ("Withdrawn", "neutral")
    if finding.closed_at is not None:
        return ("Closed", "success")
    if getattr(finding, "overdue", False):
        return ("Response overdue", "danger")
    return ("Open", "info")
