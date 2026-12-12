"""Service records, history exports and saved filters follow current unrestricted access."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from continuity import services
from continuity.models import Kind
from core.models import LabModule
from core.templatetags.ui import action_label
from documents.services import laboratory_today
from region_access.models import RegionPolicy

from .test_workspace import rows_of, url

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("change", ["regions", "module", "role"])
def test_action_lists_and_previous_exports_recheck_continuity_access(
    client, reviewer, agent, change
):
    module = LabModule.objects.create(key="continuity", is_enabled=True, revision=1)
    disruption = services.create(
        actor=reviewer,
        title="Example service desk hours",
        kind=Kind.LIMITED,
        started_at=timezone.now() - timedelta(hours=1),
        affected="Example afternoon cover.",
        actions="Updated the displayed hours.",
    )
    exercise = services.record_exercise(
        actor=reviewer,
        occurred_on=laboratory_today(),
        scenario="Example dispatch exercise",
        lessons="Review the afternoon rota.",
    )
    client.force_login(reviewer)
    for family, record in (("disruption", disruption), ("continuity-exercise", exercise)):
        response = client.post(reverse("record_history:csv", args=[family, record.pk]))
        assert response.status_code == 200
    action = "continuity.disruption_created"
    filters = url("changes", action=action)
    page = client.get(filters)
    assert page.context["total"] == 1
    exported = page.context["export_url"]
    body = client.get(exported).content.decode()
    assert action_label(action) in body and disruption.title not in body
    scoped = ReviewScope(reviewer)
    events = scoped.changes().filter(object_type__startswith="continuity.")
    uses = scoped.uses().filter(filters__action=action)
    assert events.count() == 4 and uses.exists()
    assert not ReviewScope(agent).changes().filter(object_type__startswith="continuity.").exists()
    assert not records_for(Source.CHANGES, None).filter(action=action).exists()
    assert not records_for(Source.USES, None).filter(filters__action=action).exists()
    rows = rows_of(client.get(url("uses")))
    assert rows and all(row.cells[2].missing for row in rows)
    if change == "regions":
        RegionPolicy.objects.create(is_enabled=True)
    elif change == "role":
        reviewer.groups.set(agent.groups.all())
    else:
        module.is_enabled = False
        module.save()
    assert not events.exists() and not uses.exists()
    assert not ReviewScope(reviewer).changes().filter(action=action).exists()
    if change != "role":
        assert action_label(action).encode() not in client.get(exported).content
        assert action not in dict(
            client.get(url("changes")).context["filter_form"].fields["action"].choices
        )
