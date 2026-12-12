"""Visible to all current staff roles. A performing laboratory is a quality label."""

from core.modules import require_enabled

from . import services
from .models import ExternalAssessment, ExternalFinding


def _require_reader(user):
    require_enabled(services.MODULE)
    services._current_actor(user)


def staff_assessments(user):
    _require_reader(user)
    return ExternalAssessment.objects.all()


def staff_findings(user):
    _require_reader(user)
    return ExternalFinding.objects.all()
