"""Display helpers for nonconformance pages: the tones of includes/status.html for a record's
status, its severity, an action's status and a linked record's role (the one place this module
maps states to tones)."""

from django import template

from nonconformance.models import Status

register = template.Library()

STATUS_TONES = {
    "open": "info",
    "investigating": "progress",
    "corrective_action": "progress",
    "verification": "progress",
    "closed": "neutral",
}
STATUS_STEPS = {status: number for number, status in enumerate(Status.values, start=1)}
STEP_NUMBERS = range(1, len(STATUS_STEPS) + 1)
SEVERITY_TONES = {"minor": "neutral", "major": "warning", "critical": "danger"}
ACTION_TONES = {"open": "info", "done": "success", "cancelled": "neutral"}
ROLE_TONES = {
    "involved": "info",
    "reviewed": "success",
    "affected": "warning",
    "corrected": "neutral",
}


@register.filter
def nc_status_tone(status):
    return STATUS_TONES.get(status, "neutral")


@register.filter
def nc_status_position(status):
    return {"current": STATUS_STEPS.get(status), "steps": STEP_NUMBERS}


@register.filter
def severity_tone(severity):
    return SEVERITY_TONES.get(severity, "neutral")


@register.filter
def action_tone(status):
    return ACTION_TONES.get(status, "neutral")


@register.filter
def record_role_tone(role):
    return ROLE_TONES.get(role, "neutral")


CAPA_STATUS_TONES = {
    "open": "info",
    "investigating": "progress",
    "plan_approval": "warning",
    "implementing": "progress",
    "effectiveness_check": "progress",
    "closed": "neutral",
}
CAPA_ACTION_TONES = {
    "planned": "warning",
    "open": "info",
    "done": "progress",
    "verified": "success",
    "removed": "neutral",
}
CAPA_EXTENSION_TONES = {
    "asked": "warning",
    "granted": "success",
    "refused": "danger",
    "lapsed": "neutral",
}


@register.filter
def capa_status_tone(status):
    return CAPA_STATUS_TONES.get(status, "neutral")


@register.filter
def capa_action_tone(state):
    return CAPA_ACTION_TONES.get(state, "neutral")


@register.filter
def capa_extension_tone(state):
    return CAPA_EXTENSION_TONES.get(state, "neutral")


@register.filter
def capa_kind_label(kind):
    """A plan action's kind as the page names it, from the code a sign-off stores."""
    from nonconformance.models import CapaActionKind

    return dict(CapaActionKind.choices).get(kind, kind)


@register.filter
def capa_origin_label(origin):
    """What a CAPA was opened for, as the page names it, from the code a sign-off stores."""
    from nonconformance.models import CapaOrigin

    return dict(CapaOrigin.choices).get(origin, origin)


@register.filter
def capa_state_label(state):
    """A plan action's status as the page names it, from the code a sign-off stores."""
    from nonconformance.models import CapaActionState

    return dict(CapaActionState.choices).get(state, state)


@register.filter
def signed_moment(value):
    """A time a signature records (ISO 8601, nonconformance.signing.moment) as a datetime, for the
    date filter to show in the laboratory's time zone; None when it is not one."""
    from datetime import datetime

    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


TREND_DECISION_TONES = {
    "": "warning",
    "capa_opened": "success",
    "capa_linked": "success",
    "no_capa": "neutral",
}


@register.filter
def trend_decision_tone(decision):
    return TREND_DECISION_TONES.get(decision or "", "neutral")


@register.filter
def trend_decision_label(trend):
    """A trend's decision as the lists show it: "Waiting for a decision" until one is recorded."""
    return trend.get_decision_display() if trend.decision else "Waiting for a decision"


RECURRENCE_DECISION_TONES = {"": "warning", "recurrence": "danger", "not_recurrence": "neutral"}


@register.filter
def recurrence_decision_tone(decision):
    return RECURRENCE_DECISION_TONES.get(decision or "", "neutral")


@register.filter
def recurrence_decision_label(mark):
    """A possible recurrence's decision as the lists show it: "Waiting for a decision" until one
    is recorded."""
    return mark.get_decision_display() if mark.decision else "Waiting for a decision"


@register.filter
def nc_source_label(source):
    """A nonconformance's source as the page names it, from the code a recurrence watch stores."""
    from nonconformance.models import Source

    return dict(Source.choices).get(source, source)


@register.filter
def signed_watch_pairs(facts):
    """The (area, source) pairs a signed CAPA closing's recurrence watch watches for, from the
    linked nonconformances it signed (recurrence.signed_pairs)."""
    from nonconformance.recurrence import signed_pairs

    return signed_pairs(facts)


@register.filter
def proficiency_tone(event):
    if event.acceptable is None:
        return "progress"
    return "success" if event.acceptable else "danger"


@register.simple_tag
def current_file_scan(scans, file_id):
    """Keep the current scan separate from a signed file's original facts."""
    if scans and (scan := scans.get(file_id)):
        return f"Current scan (outside the signature) · {scan.description}"
    return ""
