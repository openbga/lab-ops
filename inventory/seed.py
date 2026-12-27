"""Internal supplies for a fresh demonstration, recorded through Inventory."""

from datetime import timedelta
from decimal import Decimal

from accounts.models import User
from core import modules
from core.models import LabModule
from desk.story import LEAD

from . import services
from .models import Item


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key="inventory").exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key="inventory",
            enabled=True,
            expected_revision=0,
            reason="Demonstrate internal supplies at the example laboratory.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or not modules.is_enabled("inventory") or Item.objects.exists():
        return
    actor = User.objects.get(username=LEAD)
    laboratory = ctx.created["laboratory"]
    today = services.today()

    def item(code, name, unit, minimum):
        return services.create_item(
            actor=actor, laboratory=laboratory, code=code, name=name, unit=unit, minimum=minimum
        )

    gloves = item("GLOVE-M", "Nitrile gloves (medium)", "boxes", 4)
    lot = services.receive_lot(
        actor=actor,
        item_id=gloves.pk,
        number="GL-042",
        location="Store A · Shelf 2",
        quantity=10,
        expires_on=today + timedelta(days=15),
    )
    services.issue_stock(
        actor=actor,
        lot_id=lot.pk,
        revision=lot.revision,
        quantity=4,
        reason="Restocked the reception cupboard.",
    )

    labels = item("LABEL-01", "Thermal labels", "rolls", 5)
    services.receive_lot(
        actor=actor,
        item_id=labels.pk,
        number="LB-108",
        location="Store B · Hold shelf",
        quantity=8,
        expires_on=today - timedelta(days=2),
    )
    services.receive_lot(
        actor=actor,
        item_id=labels.pk,
        number="LB-109",
        location="Store B · Shelf 1",
        quantity=3,
        expires_on=today + timedelta(days=120),
    )

    liner = item("LINER-01", "Bench liner", "m", 5)
    roll = services.receive_lot(
        actor=actor, item_id=liner.pk, number="BL-017", location="Store A · Shelf 1", quantity=20
    )
    services.recount_stock(
        actor=actor,
        lot_id=roll.pk,
        revision=roll.revision,
        quantity=Decimal("18.75"),
        reason="The open roll was 1.25 m shorter than the recorded length.",
    )

    item("WIPES-01", "Lint-free wipes", "packs", 2)
