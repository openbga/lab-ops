"""Only administrators with deployment-wide access can review unscoped changes."""

import pytest
from django.contrib.auth.models import Group

from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from core.models import AuditEvent
from core.templatetags.ui import action_label
from region_access.models import RegionPolicy

from .test_workspace import url


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("action", "model"),
    [
        ("attachment.scan_completed", "attachments.scanrequest"),
        ("retention.period_changed", "retention.reviewperiod"),
        ("retention.hold_placed", "retention.holdchange"),
        ("retention.hold_released", "retention.holdchange"),
    ],
)
def test_review_of_administrative_activity_requires_all_regions(client, reviewer, action, model):
    event = AuditEvent.objects.create(
        actor=reviewer,
        action=action,
        object_type=model,
        object_id="91",
    )
    assert not ReviewScope(reviewer).changes().filter(pk=event.pk).exists()
    assert not records_for(Source.CHANGES, None).filter(pk=event.pk).exists()

    reviewer.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(reviewer)
    response = client.get(url("changes", action=action))
    assert response.context["total"] == 1
    export_url = response.context["export_url"]
    assert action_label(action).encode() in client.get(export_url).content
    scoped = ReviewScope(reviewer)
    assert scoped.uses().filter(filters__action=action).exists()
    assert not records_for(Source.USES, None).filter(filters__action=action).exists()

    RegionPolicy.objects.create(is_enabled=True)
    assert not scoped.changes().filter(pk=event.pk).exists()
    assert not scoped.uses().filter(filters__action=action).exists()
    assert action_label(action).encode() not in client.get(export_url).content
    assert action not in dict(
        client.get(url("changes")).context["filter_form"].fields["action"].choices
    )
