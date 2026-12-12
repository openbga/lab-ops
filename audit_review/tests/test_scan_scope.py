"""Reviewing the file scan job requires the same deployment scope as its totals."""

import pytest
from django.contrib.auth.models import Group

from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from core.models import AuditEvent
from core.templatetags.ui import action_label
from region_access.models import RegionPolicy

from .test_workspace import url


@pytest.mark.django_db
def test_only_administrators_reviewing_all_regions_see_scan_activity(client, reviewer):
    action = "attachment.scan_completed"
    event = AuditEvent.objects.create(
        actor=reviewer,
        action=action,
        object_type="attachments.scanrequest",
        object_id="91",
        after={"result": "detected"},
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
