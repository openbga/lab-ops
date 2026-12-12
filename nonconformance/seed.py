"""Demonstration seed for nonconformances (core.seeding): the module switched on, and four records
in different states, worked through the audited services at moments in the past (desk.story's
happened_at). Runs after the desk's story, whose complaints two of them concern. Three of them
link records in the example LIS (an order, an accession and a report), and the two about delivering
results to a client are linked as related. Then the example laboratory's CAPA lists (its risk
levels and root-cause methods) and two CAPAs: one opened from the late-results record, its plan
approved and signed by the supervisor and under way (one action verified, one given more time and
more time asked for the third), and one opened for a trend of refrigerator seals, its plan still a
draft. The closed record says why it needed no CAPA. Last, four trend rules written by the
supervisor once every record exists: complaints about delivering results (reached by the two
complaints and decided: no CAPA, with the reason), four or more records in two weeks (reached and
waiting for a decision), repeated problems in one area (in use, not reached)
and complaint tickets by category (decided). The CAPA lists
set a recurrence watch of 180 days, and an earlier story shows it: a labelling record in specimen
reception, its CAPA worked through to a signed closing about 170 days ago (which started the
watch) and the record closed, then a new record in the same area and from the same source raised
40 days ago, marked as a possible recurrence and waiting for the CAPA owner's decision. Its
records are older than any trend rule's period, so the trends stay as described. Synthetic data
only: example order, accession and report numbers, no patient details; the one file is a
generated temperature log."""

import itertools
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from attachments.inspection import inspect_bytes
from core import modules
from core.models import LabModule
from desk.models import ServiceRequest
from desk.story import AGENT, LEAD, TECH
from documents.sample import text_pdf
from links.models import ExternalSystem

from . import capa_services, services, trends
from .models import (
    Capa,
    CapaSettings,
    Nonconformance,
    RecurrenceWatch,
    Status,
    Trend,
    TrendRule,
)

MODULE = "nonconformance"


def seed_setup(ctx):
    """Switch the module on once. A laboratory that has switched it since keeps its choice."""
    if LabModule.objects.filter(key=MODULE).exists():
        return
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=MODULE,
        enabled=True,
        expected_revision=0,
        reason="Demonstration: the example laboratory records nonconformances here.",
    )


def _fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


@contextmanager
def happened_at(moment):
    """Run the services as if it were `moment`, a microsecond later at each reading, so the events
    of one step keep their order in the history."""
    ticks = itertools.count()
    with mock.patch(
        "django.utils.timezone.now",
        side_effect=lambda: moment + timedelta(microseconds=next(ticks)),
    ):
        yield


def _day(moment):
    return timezone.localdate(moment)


class _Clock:
    """Moments for a record's steps: each later than the last, never after `now`."""

    def __init__(self, start, now):
        self.moment, self.now = start, now

    def at(self, minutes=0, days=0):
        self.moment = min(
            self.moment + timedelta(days=days, minutes=minutes), self.now - timedelta(minutes=1)
        )
        return happened_at(self.moment)


def _step(clock, function, *, minutes=0, days=0, **kwargs):
    with transaction.atomic(), clock.at(minutes=minutes, days=days):
        nc = kwargs.get("nc")
        if nc is not None:
            kwargs["nc"] = _fresh(nc)
            kwargs["expected_revision"] = kwargs["nc"].revision
        return function(**kwargs)


def _link(clock, actor, nc, record_type, identifier, role, minutes=5):
    """Link a record in the example LIS, when the seed's systems are there."""
    system = ExternalSystem.objects.filter(key="lis", is_active=True).first()
    if system is None:
        return None
    return _step(
        clock,
        services.link_record,
        reason="Include the record reviewed.",
        minutes=minutes,
        actor=actor,
        nc=nc,
        system=system,
        record_type=record_type,
        identifier=identifier,
        role=role,
    )


def _from_complaint(users, now, ticket):
    """The waiting complaint (late results): opened from its complaint record, owned by the agent,
    an action under way."""
    agent, lead = users[AGENT], users[LEAD]
    recorded = (
        ticket.entries.filter(event_action="complaint_updated")
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    clock = _Clock(recorded or now - timedelta(hours=4), now)
    ticket = _fresh(ticket)
    with transaction.atomic(), clock.at(minutes=20):
        nc = services.open_from_complaint(
            actor=ticket.complaint_review.decided_by,
            request=ticket,
            expected_revision=ticket.revision,
            title="Results reached one clinic late three times in a month",
            description="The clinic received results late three times this month. The results "
            "were released on time; delivery missed the evening courier run.",
            severity="major",
            area="Client services and logistics",
            containment="Re-sent the late reports the same day and confirmed receipt by phone.",
        )
    _step(
        clock,
        services.set_owner,
        reason="Assign someone to investigate.",
        minutes=30,
        actor=lead,
        nc=nc,
        owner=agent,
    )
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=10,
        actor=agent,
        nc=nc,
        status=Status.INVESTIGATING,
    )
    _step(
        clock,
        services.record_investigation,
        reason="Record the findings of the review.",
        minutes=60,
        actor=agent,
        nc=nc,
        containment="Re-sent the late reports the same day and confirmed receipt by phone.",
        root_cause="The afternoon courier pickup was moved later without telling the laboratory.",
        similar_cases="Checked the other two courier routes this month: no change of pickup time.",
    )
    _step(
        clock,
        services.record_impact,
        reason="Document the results review.",
        minutes=30,
        actor=agent,
        nc=nc,
        impact="none",
        impact_assessment="Reviewed orders ORD-TEST-000042 to ORD-TEST-000050 for the clinic: "
        "results were unchanged and only delivered late.",
        client_notice="told",
        client_told_on=_day(clock.moment),
        client_told_how="Phone call to the practice manager",
        client_told_by=agent,
    )
    _link(clock, agent, nc, "order", "ORD-TEST-000042", "reviewed")
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=10,
        actor=agent,
        nc=nc,
        status=Status.CORRECTIVE_ACTION,
    )
    _step(
        clock,
        services.add_action,
        reason="Address the cause found in the review.",
        minutes=10,
        actor=agent,
        nc=nc,
        description="Agree a fixed afternoon pickup time with the courier service in writing.",
        assignee=users["demo_admin"],
        due_on=_day(now + timedelta(days=5)),
    )
    return nc


def _temperature_log():
    """A one-page synthetic temperature log, as a refrigerator's logger might print it."""
    return text_pdf(
        [
            "Specimen storage refrigerator 2 - temperature log (synthetic example)",
            "Acceptable range: 2.0 to 8.0 C. Readings every two hours.",
            "",
            "18:00   4.4 C   evening check, door closed",
            "20:00   5.1 C",
            "22:00   6.3 C",
            "00:00   7.2 C",
            "02:00   8.0 C",
            "04:00   8.6 C   above range",
            "06:00   9.0 C   above range",
            "07:00   9.1 C   morning check: door not fully closed",
            "07:10   specimens moved to the backup refrigerator",
        ]
    )


def _equipment(users, now):
    """A refrigerator excursion: owned by technical staff, one action done and one overdue."""
    tech, lead = users[TECH], users[LEAD]
    clock = _Clock(now - timedelta(days=12), now)
    with transaction.atomic(), clock.at():
        nc = services.raise_nonconformance(
            actor=tech,
            title="Specimen storage refrigerator above range overnight",
            description="The morning check found the specimen refrigerator at 9.1 °C; the "
            "acceptable range on its log is 2 to 8 °C.",
            source="equipment",
            severity="major",
            area="Specimen storage",
            containment="Moved the stored specimens to the backup refrigerator at 07:10.",
        )
    _step(
        clock,
        services.set_owner,
        reason="Assign someone to investigate.",
        minutes=45,
        actor=lead,
        nc=nc,
        owner=tech,
    )
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=tech,
        nc=nc,
        status=Status.INVESTIGATING,
    )
    _step(
        clock,
        services.record_investigation,
        reason="Record the findings of the review.",
        minutes=120,
        actor=tech,
        nc=nc,
        containment="Moved the stored specimens to the backup refrigerator at 07:10.",
        root_cause="The door seal was worn and the door did not close fully.",
        similar_cases="Checked the seals of the two other refrigerators: both intact.",
    )
    _step(
        clock,
        services.add_files,
        reason="Support the investigation with evidence.",
        minutes=10,
        actor=tech,
        nc=nc,
        description="Temperature log of the specimen refrigerator for the night of the excursion.",
        files=[inspect_bytes("specimen-refrigerator-temperature-log.pdf", _temperature_log())],
    )
    _step(
        clock,
        services.record_impact,
        reason="Document the results review.",
        minutes=60,
        actor=tech,
        nc=nc,
        impact="none",
        impact_assessment="Reviewed accessions ACC-TEST-000301 to ACC-TEST-000318 stored "
        "overnight against the laboratory's stability table: none exceeded it.",
        client_notice="not_needed",
    )
    _link(clock, tech, nc, "accession", "ACC-TEST-000301", "reviewed")
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=tech,
        nc=nc,
        status=Status.CORRECTIVE_ACTION,
    )
    seal = _step(
        clock,
        services.add_action,
        reason="Address the cause found in the review.",
        minutes=5,
        actor=tech,
        nc=nc,
        description="Replace the refrigerator's door seal.",
        assignee=tech,
        due_on=_day(clock.moment + timedelta(days=2)),
    )
    _step(
        clock,
        services.add_action,
        reason="Address the cause found in the review.",
        minutes=5,
        actor=tech,
        nc=nc,
        description="Add a weekly door-seal check to the storage checklist.",
        assignee=tech,
        due_on=_day(now - timedelta(days=3)),
    )
    _step(
        clock,
        services.finish_action,
        days=1,
        actor=tech,
        nc=nc,
        action=seal,
        done=True,
        note="Seal replaced by the service engineer; door closes fully.",
    )
    return nc


def _closed(users, now, ticket):
    """The reviewed and closed complaint (report to a former contact): raised afterwards, the
    ticket linked, worked through to an independent closing."""
    agent, lead = users[AGENT], users[LEAD]
    last = ticket.entries.order_by("-created_at").values_list("created_at", flat=True).first()
    clock = _Clock(max(last, now - timedelta(days=4)), now)
    with transaction.atomic(), clock.at(minutes=30):
        nc = services.raise_nonconformance(
            actor=lead,
            title="Report sent to a former project contact",
            description="A report went to a contact who had left the client's project, because "
            "the distribution list still held them.",
            source="complaint",
            severity="major",
            area="Reporting",
            owner=agent,
        )
    _step(
        clock,
        services.link_ticket,
        reason="The ticket reports the same incident.",
        minutes=5,
        actor=agent,
        nc=nc,
        request=ticket,
    )
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=agent,
        nc=nc,
        status=Status.INVESTIGATING,
    )
    _step(
        clock,
        services.record_investigation,
        reason="Record the findings of the review.",
        minutes=60,
        actor=agent,
        nc=nc,
        containment="Removed the former contact and re-sent the report to the current contacts.",
        root_cause="Contact changes reached the laboratory by email and were not applied to the "
        "distribution list.",
        similar_cases="Compared every project distribution list with the client's contacts: no "
        "other former contacts.",
    )
    _step(
        clock,
        services.record_impact,
        reason="Document the results review.",
        minutes=30,
        actor=agent,
        nc=nc,
        impact="not_applicable",
        impact_assessment="Report RPT-TEST-000210 was correct; only its recipients were wrong.",
        client_notice="told",
        client_told_on=_day(clock.moment),
        client_told_how="Email to the project manager",
        client_told_by=agent,
    )
    _link(clock, agent, nc, "report", "RPT-TEST-000210", "involved")
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=agent,
        nc=nc,
        status=Status.CORRECTIVE_ACTION,
    )
    action = _step(
        clock,
        services.add_action,
        reason="Address the cause found in the review.",
        minutes=5,
        actor=agent,
        nc=nc,
        description="Apply contact changes to distribution lists on the day they arrive.",
        assignee=agent,
        due_on=_day(clock.moment + timedelta(days=1)),
    )
    _step(
        clock,
        services.finish_action,
        minutes=240,
        actor=agent,
        nc=nc,
        action=action,
        done=True,
        note="Added to the client services checklist and explained to the team.",
    )
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=10,
        actor=agent,
        nc=nc,
        status=Status.VERIFICATION,
    )
    _step(
        clock,
        services.record_effectiveness,
        minutes=60,
        actor=agent,
        nc=nc,
        result="effective",
        note="Two later contact changes were applied the same day.",
    )
    _step(
        clock,
        capa_services.record_no_capa,
        minutes=10,
        actor=agent,
        nc=nc,
        note="A single missed update with a clear cause, corrected by the checklist action; no "
        "sign of a wider problem.",
    )
    _step(
        clock,
        services.close,
        minutes=30,
        actor=lead,
        nc=nc,
        note="Checked the checklist and the two later changes.",
    )
    return nc


def _unowned(users, now, laboratory=None):
    """Raised yesterday by the agent and waiting for a supervisor to choose its owner."""
    clock = _Clock(now - timedelta(days=1), now)
    with transaction.atomic(), clock.at():
        return services.raise_nonconformance(
            actor=users[AGENT],
            laboratory=laboratory,
            title="Requisitions received without a collection time",
            description="Three requisitions from one site arrived without a collection time. "
            "Accessions ACC-TEST-000330 to ACC-TEST-000332 were held until the site confirmed it.",
            source="internal",
            severity="minor",
            area="Accessioning",
        )


def seed_records(ctx):
    if Nonconformance.objects.exists() or not modules.is_enabled(MODULE):
        return
    users = User.objects.in_bulk([AGENT, LEAD, TECH, "demo_admin"], field_name="username")
    stories = ctx.created.get("requests", {})
    now = timezone.now()
    _equipment(users, now)
    late = closed = None
    if (waiting := stories.get("complaint-awaiting")) is not None:
        late = _from_complaint(users, now, ServiceRequest.objects.get(pk=waiting.pk))
    if (reviewed := stories.get("complaint-closed")) is not None:
        closed = _closed(users, now, ServiceRequest.objects.get(pk=reviewed.pk))
    if late is not None and closed is not None:
        _related(users, now, late, closed)
    _unowned(users, now, ctx.created.get("laboratory"))
    seed_dashboard_example = ctx.fresh_demo and not Capa.objects.exists()
    seed_capas(users, now)
    seed_trends(users, now)
    seed_recurrence(users, now)
    if seed_dashboard_example:
        from core.quality_seed import seed_decisions

        seed_decisions(users, now)
    if ctx.fresh_demo and stories:
        from . import proficiency, risks
        from .indicator_models import Indicator
        from .models import ProficiencyEvent, ServiceRisk

        if not ServiceRisk.objects.exists():
            risks.register_risk(
                actor=users[LEAD],
                description="One courier covers the Friday route.",
                action="Trial a backup route and compare pickup times.",
                owner=users[TECH],
                first_review_on=_day(now) + timedelta(days=7),
            )

        if not ProficiencyEvent.objects.exists():
            proficiency.create_event(
                actor=users["demo_admin"],
                program="Example program",
                reference="SPR-01",
                due_on=_day(now) + timedelta(days=12),
                laboratory=ctx.created.get("laboratory"),
                analyst=users[TECH],
                director=users[LEAD],
            )
        if not Indicator.objects.exists():
            _seed_indicators(users, now)


def _seed_indicators(users, now):
    from . import indicators
    from .indicator_models import Direction, Measure
    from .indicator_periods import shift, this_month

    current = this_month(now)
    admin = users["demo_admin"]
    indicators.create_indicator(
        actor=admin,
        owner=users[LEAD],
        name="Example response performance",
        definition="First responses that met the target, out of all met and missed responses.",
        measure=Measure.RESPONSES,
        starts_on=shift(current, -3),
        review_months=3,
        direction=Direction.MINIMUM,
        target=Decimal("90"),
    )
    indicators.create_indicator(
        actor=admin,
        owner=admin,
        name="Example service checks",
        definition="Monthly service checks recorded in the example dispatch register.",
        measure=Measure.MANUAL,
        starts_on=shift(current, -1),
        review_months=1,
        direction=Direction.MINIMUM,
        target=Decimal("4"),
        unit="checks",
    )


RISK_LEVELS = "Low\nMedium\nHigh"
WATCH_DAYS = 180
ROOT_CAUSE_METHODS = "Five whys\nCause and effect (fishbone) diagram\nProcess mapping\nFault tree"


def seed_capas(users, now):
    """The example laboratory's CAPA lists and two CAPAs (see the module docstring), once."""
    if Capa.objects.exists():
        return
    lead = users[LEAD]
    # Before the recurrence story's CAPA (seed_recurrence), whose closing starts a watch.
    with transaction.atomic(), happened_at(now - timedelta(days=210)):
        lists = capa_services.current_settings()
        if not CapaSettings.objects.filter(pk=1).exists():
            capa_services.save_settings(
                reason="Align the lists with the revised procedure.",
                actor=lead,
                expected_revision=lists.revision,
                risk_levels=RISK_LEVELS,
                root_cause_methods=ROOT_CAUSE_METHODS,
                recurrence_watch_days=WATCH_DAYS,
            )
    late = Nonconformance.objects.filter(
        source_request__isnull=False, status=Status.CORRECTIVE_ACTION
    )
    if (record := late.first()) is not None:
        _courier_capa(users, now, record)
    fridge = Nonconformance.objects.filter(source="equipment").first()
    if fridge is not None:
        _seal_capa(users, now, fridge)


def _listed(name, value):
    """`value` when the laboratory's list `name` offers it, else nothing: a laboratory that kept
    lists of its own before the examples were added keeps them, and the examples record none."""
    return value if value in getattr(capa_services.current_settings(), name) else ""


def _pickup_note():
    """A one-page synthetic note of an agreed courier pickup time."""
    return text_pdf(
        [
            "Courier pickup time - agreed note (synthetic example)",
            "Route: afternoon. Pickup at the laboratory dock: 17:30, Monday to Friday.",
            "Agreed by email with the courier's dispatch; countersigned by both parties.",
            "Filed with the courier contract, annex B.",
        ]
    )


def _capa_step(clock, function, *, minutes=0, days=0, **kwargs):
    with transaction.atomic(), clock.at(minutes=minutes, days=days):
        capa = kwargs.get("capa")
        if capa is not None:
            kwargs["capa"] = _fresh(capa)
            kwargs["expected_revision"] = kwargs["capa"].revision
        return function(**kwargs)


def _courier_capa(users, now, nc):
    """Opened by the supervisor from the late-results record, owned by the agent: investigated,
    a plan of three actions and its effectiveness check approved and signed (revision 1); one
    action done, with a file and a
    linked record as its evidence, and verified by the supervisor, one given two more weeks, and
    more time asked for the third, waiting for the supervisor to decide."""
    agent, lead, admin = users[AGENT], users[LEAD], users["demo_admin"]
    clock = _Clock(_fresh(nc).updated_at, now)
    capa = _step(
        clock,
        capa_services.open_from_nonconformance,
        reason="Follow-up is needed to prevent recurrence.",
        minutes=30,
        actor=users["demo_admin"],
        nc=nc,
        title="Courier pickup changes reach the laboratory",
        problem="Changes to courier pickup times are not passed on to the laboratory, so "
        "released results miss the run that delivers them.",
        owner=agent,
    )
    _capa_step(
        clock,
        capa_services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=agent,
        capa=capa,
        status="investigating",
    )
    _capa_step(
        clock,
        capa_services.record_investigation,
        reason="Record the findings of the review.",
        minutes=90,
        actor=agent,
        capa=capa,
        extent="Checked the pickup times of all three courier routes for the last three months "
        "against the delivery log: only the afternoon route changed.",
        risk_level=_listed("risk_levels", "Medium"),
        risk_reasoning="A further unannounced change would delay results to every client on "
        "that route; it has happened once in three months.",
        root_cause="The courier service announces schedule changes to its own dispatch only; "
        "no one is named to tell the laboratory.",
        root_cause_method=_listed("root_cause_methods", "Five whys"),
    )
    actions = [
        (
            "correction",
            "Agree the current afternoon pickup time in writing.",
            agent,
            1,
            "A signed note of the pickup time is filed with the courier contract.",
        ),
        (
            "corrective",
            "Name a courier contact who tells the laboratory of any schedule change.",
            admin,
            6,
            "The contract annex names the contact and the notice period.",
        ),
        (
            "preventive",
            "Check pickup times against the delivery log every month.",
            agent,
            30,
            "The monthly check is on the client services checklist, with its first result.",
        ),
    ]
    added = []
    for kind, description, owner, days, done_when in actions:
        added.append(
            _capa_step(
                clock,
                capa_services.add_action,
                reason="Address the cause found in the review.",
                minutes=5,
                actor=agent,
                capa=capa,
                kind=kind,
                description=description,
                owner=owner,
                due_on=_day(clock.moment + timedelta(days=days)),
                done_when=done_when,
            )
        )
    _capa_step(
        clock,
        capa_services.plan_check,
        reason="Confirm the planned actions will work.",
        minutes=10,
        actor=agent,
        capa=capa,
        check_plan="Compare the delivery log with the courier's pickup times for the two months "
        "after the last action is done: effective when no released result misses its run "
        "because of a pickup change.",
        check_from=_day(clock.moment + timedelta(days=75)),
    )
    _capa_step(
        clock,
        capa_services.submit_plan,
        note="The proposed plan is ready for review.",
        minutes=10,
        actor=agent,
        capa=capa,
    )
    _capa_step(
        clock,
        capa_services.approve_plan,
        reason="The proposed actions address the cause.",
        minutes=60,
        actor=lead,
        capa=capa,
    )
    _capa_step(
        clock,
        capa_services.finish_action,
        minutes=120,
        actor=agent,
        capa=capa,
        action=added[0],
        note="Pickup at 17:30 agreed by email and countersigned; filed with the contract.",
    )
    # Its evidence: the countersigned note, and the first run collected at the new time.
    _capa_step(
        clock,
        capa_services.add_evidence_files,
        reason="Document the completed work.",
        minutes=5,
        actor=agent,
        capa=capa,
        action=added[0],
        description="Countersigned note of the 17:30 pickup time",
        files=[inspect_bytes("courier-pickup-time-note.pdf", _pickup_note())],
    )
    system = ExternalSystem.objects.filter(key="lis", is_active=True).first()
    if system is not None:
        _capa_step(
            clock,
            capa_services.link_evidence_record,
            reason="Include the supporting record.",
            minutes=5,
            actor=agent,
            capa=capa,
            action=added[0],
            system=system,
            record_type="shipment",
            identifier="SHP-TEST-000117",
            display_label="First run collected at 17:30",
        )
    _capa_step(
        clock,
        capa_services.verify_action,
        minutes=45,
        actor=lead,
        capa=capa,
        action=added[0],
        result="verified",
        note="Read the countersigned note in the contract file.",
    )
    extension = _capa_step(
        clock,
        capa_services.ask_extension,
        minutes=30,
        actor=admin,
        capa=capa,
        action=added[1],
        new_due_on=added[1].due_on + timedelta(days=14),
        reason="The courier's contracts team reviews the annex before it is signed; they meet "
        "in two weeks.",
    )
    _capa_step(
        clock,
        capa_services.decide_extension,
        minutes=60,
        actor=lead,
        capa=capa,
        extension=extension,
        decision="granted",
        note="The extra two weeks allow the contracts team to review the annex.",
    )
    _capa_step(
        clock,
        capa_services.ask_extension,
        minutes=20,
        actor=agent,
        capa=capa,
        action=added[2],
        new_due_on=added[2].due_on + timedelta(days=7),
        reason="The first monthly check falls in the week the laboratory is closed.",
    )
    return capa


def _seal_capa(users, now, nc):
    """Opened by the supervisor for a trend of worn door seals, owned by technical staff and
    linked to the refrigerator record: investigated, its plan a draft of two actions and its
    effectiveness check."""
    tech = users[TECH]
    clock = _Clock(_fresh(nc).updated_at, now)
    with transaction.atomic(), clock.at(minutes=60):
        capa = capa_services.raise_capa(
            actor=users["demo_admin"],
            title="Refrigerator door seals wear out before the yearly service",
            problem="Door seals on the specimen refrigerators wear out within the year between "
            "services, so a door can stay open overnight unnoticed.",
            origin="trend",
            owner=tech,
        )
    _capa_step(
        clock,
        capa_services.link_nonconformance,
        reason="The plan addresses this incident.",
        minutes=5,
        actor=tech,
        capa=capa,
        nc=nc,
    )
    _capa_step(
        clock,
        capa_services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=tech,
        capa=capa,
        status="investigating",
    )
    _capa_step(
        clock,
        capa_services.record_investigation,
        reason="Record the findings of the review.",
        minutes=60,
        actor=tech,
        capa=capa,
        extent="Checked the seals of all three specimen refrigerators and the freezer.",
        risk_level=_listed("risk_levels", "High"),
        risk_reasoning="An open door overnight can take stored specimens out of range.",
        root_cause="The service contract replaces seals once a year; heavy daily use wears them "
        "out sooner.",
        root_cause_method=_listed("root_cause_methods", "Cause and effect (fishbone) diagram"),
    )
    for kind, description, days, done_when in (
        (
            "corrective",
            "Ask the service company to replace door seals every six months.",
            14,
            "The service contract lists a six-monthly seal replacement.",
        ),
        (
            "preventive",
            "Fit door-open alarms to the specimen refrigerators.",
            21,
            "Each refrigerator's alarm is tested and logged.",
        ),
    ):
        _capa_step(
            clock,
            capa_services.add_action,
            reason="Address the cause found in the review.",
            minutes=5,
            actor=tech,
            capa=capa,
            kind=kind,
            description=description,
            owner=tech,
            due_on=_day(clock.moment + timedelta(days=days)),
            done_when=done_when,
        )
    _capa_step(
        clock,
        capa_services.plan_check,
        reason="Confirm the planned actions will work.",
        minutes=10,
        actor=tech,
        capa=capa,
        check_plan="Read the refrigerators' temperature records and door alarm log for three "
        "months after the alarms are fitted: effective when no door is found open overnight.",
        check_from=_day(clock.moment + timedelta(days=120)),
    )
    return capa


def _related(users, now, late, closed):
    """The late results and the report sent to a former contact both concern delivering results
    to a client: the late record's owner links the closed one as related, after both happened."""
    late, closed = _fresh(late), _fresh(closed)
    clock = _Clock(max(late.updated_at, closed.updated_at), now)
    _step(
        clock,
        services.add_relation,
        reason="Both incidents concern the same process.",
        minutes=10,
        actor=users[AGENT],
        nc=late,
        other=closed,
        relation=services.RELATED,
    )


TREND_RULES = (
    ("Complaints about delivering results", ["complaint"], "all", 30, 2),
    ("Four or more nonconformances in two weeks", [], "all", 14, 4),
    ("Repeated problems in one area", [], "area", 30, 3),
)
NO_CAPA_NOTE = (
    "The two complaints have different causes: a courier pickup change and a contact list out of "
    "date. Each has its own corrective action, and the late results have a CAPA."
)


def seed_trends(users, now):
    """The example laboratory's trend rules (see the module docstring), written by the supervisor
    after the last record was raised, so saving each counts them; once."""
    if TrendRule.objects.exists() or not Nonconformance.objects.exists():
        return
    lead = users[LEAD]
    latest = Nonconformance.objects.order_by("-raised_at").values_list("raised_at", flat=True)[0]
    clock = _Clock(latest, now)
    for name, sources, grouping, period_days, threshold in TREND_RULES:
        with transaction.atomic(), clock.at(minutes=1):
            trends.create_rule(
                actor=lead,
                name=name,
                sources=sources,
                grouping=grouping,
                period_days=period_days,
                threshold=threshold,
            )
    complaints = Trend.objects.filter(rule__name=TREND_RULES[0][0], decision="").first()
    if complaints is not None:
        with transaction.atomic(), clock.at(minutes=1):
            trends.record_no_capa(
                actor=lead,
                trend=complaints,
                expected_revision=complaints.revision,
                note=NO_CAPA_NOTE,
            )

    category = trends.ticket_categories().filter(key="complaint").first()
    if category:
        with transaction.atomic(), happened_at(now - timedelta(seconds=30)):
            _, reached = trends.create_rule(
                actor=lead,
                name="Repeated complaint tickets",
                ticket_kind="complaint",
                grouping="category",
                categories=[category.pk],
                period_days=14,
                threshold=2,
            )
        for trend in reached:
            with transaction.atomic(), happened_at(now - timedelta(seconds=10)):
                trends.record_no_capa(
                    actor=lead,
                    trend=trend,
                    expected_revision=trend.revision,
                    reading=trends.ticket_reading(
                        trend.counted.values_list("ticket_id", flat=True)
                    ),
                    note="Different issues. Continue the individual complaint reviews.",
                )


RECEPTION = "Specimen reception"


def seed_recurrence(users, now):
    """The recurrence story (see the module docstring), once, while the laboratory's watch period
    is set: a record in specimen reception and its CAPA closed about 170 days ago, then a new record
    in the same area and from the same source, 40 days ago, marked as a possible recurrence."""
    if (
        RecurrenceWatch.objects.exists()
        or not capa_services.current_settings().recurrence_watch_days
    ):
        return
    tech, lead, agent = users[TECH], users[LEAD], users[AGENT]
    clock = _Clock(now - timedelta(days=200), now)
    with transaction.atomic(), clock.at():
        nc = services.raise_nonconformance(
            actor=lead,
            title="Specimen labels printed with the wrong collection time",
            description="Labels for one morning's specimens carried the time they were received "
            "instead of the time they were collected.",
            source="internal",
            severity="minor",
            area=RECEPTION,
            owner=tech,
        )
    capa = _step(
        clock,
        capa_services.open_from_nonconformance,
        reason="Follow-up is needed to prevent recurrence.",
        minutes=60,
        actor=users["demo_admin"],
        nc=nc,
        title="Collection times on specimen labels",
        problem="Specimen labels can carry the time a specimen was received instead of the time "
        "it was collected.",
        owner=tech,
    )
    _capa_step(
        clock,
        capa_services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=tech,
        capa=capa,
        status="investigating",
    )
    _capa_step(
        clock,
        capa_services.record_investigation,
        reason="Record the findings of the review.",
        minutes=60,
        actor=tech,
        capa=capa,
        extent="Checked the labels printed in reception over the previous month: only that "
        "morning's labels were wrong.",
        risk_level=_listed("risk_levels", "Medium"),
        risk_reasoning="A wrong collection time can make a time-sensitive test look valid.",
        root_cause="The label template took the receipt time when the collection time was left "
        "empty at entry.",
        root_cause_method=_listed("root_cause_methods", "Five whys"),
    )
    action = _capa_step(
        clock,
        capa_services.add_action,
        reason="Address the cause found in the review.",
        minutes=5,
        actor=tech,
        capa=capa,
        kind="corrective",
        description="Make the collection time required before a label prints.",
        owner=tech,
        due_on=_day(clock.moment + timedelta(days=10)),
        done_when="A label cannot print without a collection time.",
    )
    _capa_step(
        clock,
        capa_services.plan_check,
        reason="Confirm the planned actions will work.",
        minutes=10,
        actor=tech,
        capa=capa,
        check_plan="Compare a month of reception labels with the collection times on the "
        "requests: effective when none differs.",
        check_from=_day(clock.moment + timedelta(days=30)),
    )
    _capa_step(
        clock,
        capa_services.submit_plan,
        note="The proposed plan is ready for review.",
        minutes=10,
        actor=tech,
        capa=capa,
    )
    _capa_step(
        clock,
        capa_services.approve_plan,
        reason="The proposed actions address the cause.",
        minutes=60,
        actor=lead,
        capa=capa,
    )
    _capa_step(
        clock,
        capa_services.finish_action,
        days=3,
        actor=tech,
        capa=capa,
        action=action,
        note="The entry screen now refuses a label without a collection time.",
    )
    _capa_step(
        clock,
        capa_services.verify_action,
        days=1,
        actor=lead,
        capa=capa,
        action=action,
        result="verified",
        note="Tried to print a label with no collection time: refused.",
    )
    _capa_step(
        clock,
        capa_services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=5,
        actor=tech,
        capa=capa,
        status="effectiveness_check",
    )
    _capa_step(
        clock,
        capa_services.record_effectiveness,
        days=27,
        actor=tech,
        capa=capa,
        result="effective",
        note="Compared 412 reception labels with their requests: no collection time differed.",
    )
    _capa_step(
        clock,
        capa_services.close,
        days=1,
        actor=lead,
        capa=capa,
        note="The check found no wrong collection time in a month of labels.",
    )
    # The record it answered, worked through to its own closing.
    _step(
        clock,
        services.change_status,
        reason="Move to the next stage of the investigation.",
        minutes=30,
        actor=tech,
        nc=nc,
        status=Status.INVESTIGATING,
    )
    _step(
        clock,
        services.record_investigation,
        reason="Record the findings of the review.",
        minutes=10,
        actor=tech,
        nc=nc,
        containment="Reprinted that morning's labels from the requests.",
        root_cause="See the CAPA: the label template's fallback to the receipt time.",
    )
    _step(
        clock,
        services.record_impact,
        reason="Document the results review.",
        minutes=10,
        actor=tech,
        nc=nc,
        impact="none",
        impact_assessment="No result from that morning depended on the collection time.",
    )
    for status in (Status.CORRECTIVE_ACTION, Status.VERIFICATION):
        _step(
            clock,
            services.change_status,
            reason="Move to the next stage of the investigation.",
            minutes=5,
            actor=tech,
            nc=nc,
            status=status,
        )
    _step(
        clock,
        services.record_effectiveness,
        minutes=10,
        actor=tech,
        nc=nc,
        result="effective",
        note="The CAPA's check found it effective.",
    )
    _step(
        clock,
        services.close,
        minutes=30,
        actor=lead,
        nc=nc,
        note="Its CAPA is closed and found effective.",
    )
    # Raised during the watch, in the same area and from the same source: marked as a possible
    # recurrence of the CAPA, waiting for its owner's decision.
    later = _Clock(now - timedelta(days=40), now)
    with transaction.atomic(), later.at():
        services.raise_nonconformance(
            actor=agent,
            title="Collection time missing from two specimen labels",
            description="Two labels printed at reception showed no collection time.",
            source="internal",
            severity="minor",
            area=RECEPTION,
        )
