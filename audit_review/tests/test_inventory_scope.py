"""Inventory changes remain subject to the reader's current access on every review."""

import pytest

from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from core.models import LabModule
from core.templatetags.ui import action_label
from inventory import services
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy

from .test_people import counts
from .test_workspace import rows_of, url


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["scope", "module"])
def test_inventory_changes_exports_people_and_old_filters_follow_current_access(
    client, reviewer, supervisor, change
):
    module = LabModule.objects.create(key="inventory", is_enabled=True, revision=1)
    item = services.create_item(
        actor=supervisor,
        laboratory=PerformingLaboratory.objects.create(code="INVREV", name="Example review lab"),
        code="SLEEVE",
        name="Example sleeve",
        unit="boxes",
    )
    lot = services.receive_lot(
        actor=supervisor,
        item_id=item.pk,
        number="EX101",
        location="Shelf 1",
        quantity=6,
    )
    reason = "Two boxes found in a second cupboard."
    services.recount_stock(
        actor=supervisor,
        lot_id=lot.pk,
        revision=lot.revision,
        quantity=8,
        reason=reason,
    )
    client.force_login(reviewer)
    action = "inventory.recount"
    page = client.get(url("changes", action=action))
    assert page.context["total"] == 1
    exported = page.context["export_url"]
    body = client.get(exported).content.decode()
    assert action_label(action) in body
    assert reason not in body and item.name not in body and lot.number not in body
    assert counts(client.get(url("people")), supervisor)["changes"] == 3
    scope = ReviewScope(reviewer)
    events = scope.changes().filter(object_type__startswith="inventory.")
    uses = scope.uses().filter(filters__action=action)
    assert events.count() == 3 and uses.exists()
    assert not records_for(Source.CHANGES, None).filter(action=action).exists()
    assert not records_for(Source.USES, None).filter(filters__action=action).exists()
    rows = rows_of(client.get(url("uses")))
    assert rows and all(row.cells[2].missing for row in rows)

    if change == "scope":
        RegionPolicy.objects.create(is_enabled=True)
    else:
        module.is_enabled = False
        module.save()
    assert not events.exists() and not uses.exists()
    assert counts(client.get(url("people")), supervisor) is None
    assert action_label(action).encode() not in client.get(exported).content
    choices = client.get(url("changes")).context["filter_form"].fields["action"].choices
    assert action not in dict(choices)
