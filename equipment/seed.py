"""One synthetic dispatch asset with two dates the example laboratory entered."""

from datetime import timedelta

from accounts.models import User
from core import modules
from core.models import LabModule
from desk.story import LEAD, TECH
from documents.services import laboratory_today

from . import services
from .models import Asset, Kind


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key="equipment").exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key="equipment",
            enabled=True,
            expected_revision=0,
            reason="Include the dispatch office in the equipment demonstration.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or not modules.is_enabled("equipment") or Asset.objects.exists():
        return
    today = laboratory_today()
    owner = User.objects.get(username=TECH)
    asset = services.create(
        actor=User.objects.get(username=LEAD),
        tag="DISP-01",
        name="Dispatch scale",
        location="Dispatch office",
        custodian=owner,
        calibration_due_on=today + timedelta(days=18),
    )
    services.record(
        actor=owner,
        asset=asset,
        expected_revision=asset.revision,
        kind=Kind.MAINTENANCE,
        occurred_on=today - timedelta(days=14),
        note="Service visit recorded in the dispatch office log, reference EX-170.",
        next_due_on=today + timedelta(days=5),
    )
