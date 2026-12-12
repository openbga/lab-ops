"""A supplier and two independent example agreements for a new demonstration."""

from datetime import timedelta

from accounts.models import User
from attachments.inspection import inspect_bytes
from core import modules
from core.models import LabModule
from desk.story import LEAD, MANAGER
from documents.services import laboratory_today

from . import services, suppliers
from .models import Agreement, Approval, Kind, Supplier


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key="agreements").exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key="agreements",
            enabled=True,
            expected_revision=0,
            reason="Show examples of supplier evaluation and client agreement review.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or not modules.is_enabled("agreements"):
        return
    if Supplier.objects.exists() or Agreement.objects.exists():
        return
    today = laboratory_today()
    lead = User.objects.get(username=LEAD)
    supplier = suppliers.create(
        actor=lead,
        name="Example Dispatch Partners",
        kind=Kind.SERVICE,
        service="Courier service",
        approval=Approval.APPROVED,
        evaluated_on=today - timedelta(days=30),
        evaluation_note="The dispatch desk confirmed coverage of all scheduled office routes.",
    )
    services.create(
        actor=lead,
        supplier=supplier,
        expected_revision=supplier.revision,
        title="Courier service terms",
        starts_on=today - timedelta(days=21),
        ends_on=today + timedelta(days=90),
        files=[inspect_bytes("terms.txt", b"Example courier service for the dispatch office.")],
    )
    clinic = ctx.created["clients"]["EXCLIN"]
    clinic.refresh_from_db()
    services.create(
        actor=User.objects.get(username=MANAGER),
        client=clinic,
        expected_revision=clinic.revision,
        title="Client contact agreement",
        starts_on=today - timedelta(days=7),
        reviewer=lead,
        review_due_on=today + timedelta(days=14),
        files=[inspect_bytes("contacts.txt", b"Example agreement to review office contacts.")],
    )
