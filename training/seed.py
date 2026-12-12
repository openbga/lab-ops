"""Synthetic administrative training, including a reviewed session and one awaiting review."""

from datetime import timedelta

from accounts.models import User
from attachments.inspection import inspect_bytes
from core import modules
from core.models import LabModule
from documents.sample import text_pdf
from documents.selectors import in_effect
from documents.services import laboratory_today

from .competence.models import Outcome
from .competence.services import grant_authorization, record_assessment
from .declarations.seed import seed_declarations
from .models import TrainingRecord, TrainingType
from .personnel.models import CredentialKind
from .personnel.services import add_credential, set_supervisor
from .policies import MODULE
from .services import create_record, review_record


def seed_setup(ctx):
    if ctx.fresh_demo and not LabModule.objects.filter(key=MODULE).exists():
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key=MODULE,
            enabled=True,
            expected_revision=0,
            reason="The example laboratory keeps training records.",
        )


def seed_records(ctx):
    if not ctx.fresh_demo or TrainingRecord.objects.exists() or not modules.is_enabled(MODULE):
        return
    names = ("demo_supervisor", "demo_admin", "demo_technical", "demo_client_services")
    users = User.objects.in_bulk(names, field_name="username")
    if len(users) != len(names):
        return
    manager, admin, tech, agent = (users[name] for name in names)
    # The day for grant ends can be ahead of the laboratory clock on a historical reset.
    # A completed training session must have happened by the laboratory's own day.
    today = laboratory_today()
    completed = today - timedelta(days=15)
    policy = None
    if modules.is_enabled("documents"):
        policy = in_effect(completed).filter(document__number="POL-PRIV-001").first()
    session = create_record(
        actor=manager,
        kind=TrainingType.PRIVACY,
        topic="Privacy at the service desk",
        version=policy,
        completed_on=completed,
        method="Workshop",
        trainer="Mira Example",
        attendees=[agent, tech],
        summary="Confidentiality responsibilities and the updated client privacy policy.",
    )
    review_record(
        actor=admin,
        record_id=session.record_id,
        expected_revision=session.revision,
        note="Checked both names against the attendance sheet.",
    )
    create_record(
        actor=manager,
        kind=TrainingType.GENERAL,
        topic="Handling client feedback",
        completed_on=today,
        method="Team meeting",
        trainer="Alex Example",
        attendees=[agent],
        repeat_months=6,
    )
    record_assessment(
        actor=manager,
        person=agent,
        area="Dispatch desk",
        assessed_on=completed,
        assessor="Mira Example",
        assessor_role="Service desk supervisor",
        outcome=Outcome.PASS,
        repeat_months=6,
        elements=[
            {"name": "Log a handoff", "assessed_on": completed, "method": "Observation"},
            {"name": "Route a callback", "assessed_on": completed, "method": "Desk exercise"},
        ],
    )
    grant_authorization(
        actor=manager,
        person=agent,
        task="Dispatch handoff",
        authorizer="Alex Example",
        granted_on=today,
    )
    set_supervisor(
        actor=admin,
        person=tech,
        expected_revision=0,
        supervisor=manager,
        reason="Assign the example dispatch supervisor.",
    )
    seed_declarations(supervisor=manager, person=tech, today=today)
    name = "Dispatch coordination certificate"
    add_credential(
        actor=manager,
        person=tech,
        kind=CredentialKind.CERTIFICATION,
        name=name,
        issuer="Example Service Training Centre",
        identifier="EX-042",
        issued_on=completed,
        valid_until=today + timedelta(days=25),
        files=[inspect_bytes("example.pdf", text_pdf([name, "EX-042", "Fictional example"]))],
    )
