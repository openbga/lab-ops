import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.forms.models import model_to_dict

from .history import _audit_reason, _event
from .models import AuditEvent


def record_event(*, actor, action, obj, before=None, after=None, reason=""):
    if not connection.in_atomic_block:
        raise RuntimeError("Audit events must share the domain transaction.")
    event = AuditEvent.objects.create(
        actor=actor,
        action=action,
        object_type=obj._meta.label_lower,
        object_id=str(obj.pk),
        before=before or {},
        after=after or {},
        reason=reason or _audit_reason(),
    )
    _event(event)
    return event


def snapshot(obj):
    """Serializable field snapshot; never call this on credentials/account models."""
    values = model_to_dict(obj)
    for field in obj._meta.many_to_many:
        if field.name in values:
            values[field.name] = sorted(row.pk for row in values[field.name])
    return json.loads(json.dumps(values, cls=DjangoJSONEncoder))
