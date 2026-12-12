"""Demonstration seed for internal audits (core.seeding): the module switched on, the example
laboratory's finding classes, and four audits in different states, worked through the audited
services at moments in the past (nonconformance.seed.happened_at). The supervisor is the lead
auditor of each, as supervisors may be; no account is given Can conduct internal audits.

- Closed, about four months ago: specimen reception, with a checklist, an accession in the
  example LIS and the specimen rejection log listed as examined, a minor nonconformity
  answered by the seeded labelling nonconformance (linked, not opened, so the quality records
  keep the counts nonconformance.seed describes) and an observation, the report signed and
  acknowledged by the client services member who manages the area, and both findings closed.
- Reported three weeks ago: complaint handling, audited by the supervisor although they lead the
  client services team (their statement says why), with a minor nonconformity answered by the
  seeded courier CAPA, whose response was due two weeks after it was recorded and is now past
  its date (the account manager's My work and the audit summary count it), and an opportunity
  for improvement; the report waits for the account manager to acknowledge it.
- In progress since two days ago: equipment records in the technical area, the glucose procedure
  and, last, the story's recollection ticket listed as examined with a refrigerator's temperature
  record as a file, the checklist half answered and one finding recorded.
- Planned for next month: document control, with its checklist written.

Before them, the example laboratory's audit programme for twelve whole months (from the first day
of the month eight months ago), written by the supervisor and approved by the administrator: four
items, each audit above planned from one of them, so its coverage shows a part audited, one in
progress, two overdue, one planned and others due; a fifth item (reporting of results) added two
months ago and approved as revision 2. Only when no programme exists yet: a laboratory that wrote
its own keeps it, and the audits are then planned without one.

Runs after the nonconformance seed, whose records two findings link. Synthetic data only."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from attachments.inspection import inspect_bytes
from core import modules
from core.models import LabModule
from desk.models import ServiceRequest
from desk.story import AGENT, LEAD, MANAGER, TECH
from documents.sample import text_pdf
from links.models import ExternalSystem
from nonconformance.models import Capa, CapaStatus, Nonconformance
from nonconformance.seed import happened_at
from teams.models import Team

from . import assessment_services, programme_services, services
from .models import Answer, Audit, AuditSettings, ExternalAssessment, Programme

MODULE = "internal_audits"
ACTION_CLASSES = "Major nonconformity\nMinor nonconformity"
OTHER_CLASSES = "Observation\nOpportunity for improvement"


def seed_setup(ctx):
    """Switch the module on once. A laboratory that has switched it since keeps its choice."""
    if LabModule.objects.filter(key=MODULE).exists():
        return
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=MODULE,
        enabled=True,
        expected_revision=0,
        reason="Demonstration: the example laboratory records its internal audits here.",
    )


def _day(moment):
    """The laboratory's date at `moment` (settings.TIME_ZONE), whatever zone is active."""
    return timezone.localdate(moment, timezone.get_default_timezone())


def _fresh(audit):
    return Audit.objects.get(pk=audit.pk)


class _Clock:
    """Moments for an audit's steps: each later than the last, never after `now`."""

    def __init__(self, start, now):
        self.moment, self.now = start, now

    def at(self, minutes=0, days=0):
        self.moment = min(
            self.moment + timedelta(days=days, minutes=minutes), self.now - timedelta(minutes=1)
        )
        return happened_at(self.moment)


def _step(clock, function, *, minutes=0, days=0, **kwargs):
    with transaction.atomic(), clock.at(minutes=minutes, days=days):
        audit = kwargs.get("audit")
        if audit is not None:
            kwargs["audit"] = _fresh(audit)
            kwargs["expected_revision"] = kwargs["audit"].revision
        return function(**kwargs)


def _team(slug):
    return Team.objects.filter(slug=slug, is_active=True).first()


def _plan(
    clock,
    lead,
    *,
    title,
    areas,
    processes,
    requirements,
    criteria,
    days,
    length,
    team,
    manager,
    item=None,
):
    start = _day(clock.moment) + timedelta(days=days)
    return _step(
        clock,
        services.create_audit,
        actor=lead,
        title=title,
        areas=areas,
        processes=processes,
        requirements=requirements,
        criteria=criteria,
        planned_from=start,
        planned_to=start + timedelta(days=length),
        team=team,
        manager=manager,
        lead=lead,
        items=[item] if item is not None else [],
    )


def _questions(clock, lead, audit, lines, reference=""):
    return _step(
        clock,
        services.add_questions,
        minutes=20,
        actor=lead,
        audit=audit,
        questions="\n".join(lines),
        reference=reference,
        reason="Cover the planned checks.",
    )


def _answer(clock, lead, audit, question, answer, note=""):
    _step(
        clock,
        services.answer_question,
        minutes=25,
        actor=lead,
        audit=audit,
        question=question,
        answer=answer,
        note=note,
        reason="Record the outcome of the inspection.",
    )


def _class(name, classes):
    """(class, needs action): `name` when the laboratory's list `classes` holds it; else the first
    class on the list that needs corrective action, or not, as `name` does in the seed's own lists;
    None when there is none. A laboratory that wrote its own classes before the first audit was
    seeded keeps them."""
    for entry, action in classes:
        if entry == name:
            return entry, action
    needs_action = name in ACTION_CLASSES.split("\n")
    return next(((e, a) for e, a in classes if a == needs_action), None)


def _record_example(
    *, actor, audit, expected_revision, finding_class, respond_in_days=None, **values
):
    """Record an example finding with a class chosen from the laboratory's list as it is held
    now (FOR SHARE, until this step commits): a class saved meanwhile waits for it.
    `respond_in_days`: its response date, counted from the laboratory's day at this step, the
    day the finding is recorded."""
    chosen = _class(finding_class, services.classes_of(services.current_settings(share=True)))
    if chosen is None:
        return None
    name, needs_action = chosen
    if respond_in_days is not None:
        values["respond_by"] = services.laboratory_today() + timedelta(days=respond_in_days)
    if needs_action and values.get("respond_by") is None:
        # A class the laboratory's own list says needs corrective action needs a response date.
        values["respond_by"] = services.laboratory_today() + timedelta(days=30)
    return services.record_finding(
        actor=actor,
        audit=audit,
        expected_revision=expected_revision,
        finding_class=name,
        class_rule=needs_action,
        **values,
        reason="Document the inspection evidence.",
    )


def _finding(clock, lead, audit, **values):
    return _step(clock, _record_example, minutes=15, actor=lead, audit=audit, **values)


def _link(clock, actor, audit, finding, number):
    """Link a seeded record to the finding, while the nonconformance module is on (a laboratory
    that switched it off keeps its choice)."""
    if not number or finding is None or not modules.is_enabled("nonconformance"):
        return
    _step(
        clock,
        services.link_record,
        minutes=30,
        actor=actor,
        audit=audit,
        finding=finding,
        number=number,
        reason="Track follow-up work.",
    )


PROGRAMME_ITEMS = {
    "reception": dict(
        area="Specimen reception",
        processes="Receipt, accessioning and labelling of specimens",
        requirements="SOP-REC-001, SOP-REC-004; ISO 15189 clause 7.2",
        audits_due=2,
        factors=["importance", "nonconformances"],
        reason="Every specimen passes through it, and labelling errors were the most frequent "
        "nonconformance last year.",
    ),
    "complaints": dict(
        area="Client services",
        processes="Complaint handling",
        requirements="SOP-CS-002; ISO 15189 clause 7.7",
        audits_due=1,
        factors=["complaints", "previous_results"],
        reason="Complaints are few, and last year's audit found the process working.",
    ),
    "equipment": dict(
        area="Technical area",
        processes="Equipment records, maintenance and temperature monitoring",
        requirements="SOP-TECH-010; ISO 15189 clause 6.4",
        audits_due=4,
        factors=["importance", "changes"],
        reason="A new analyser and new refrigerators were installed this year.",
    ),
    "documents": dict(
        area="Quality office",
        processes="Document control and records",
        requirements="SOP-QA-001; ISO 15189 clause 8.3",
        audits_due=1,
        factors=["previous_results"],
        reason="Stable process; last year's audit found no nonconformity.",
    ),
}
LATER_ITEM = dict(
    area="Reporting",
    processes="Release and correction of reports",
    requirements="SOP-REP-003; ISO 15189 clause 7.4",
    audits_due=1,
    factors=["complaints", "nonconformances"],
    reason="Two complaints about corrected reports this year.",
)


def _period(now):
    """Twelve whole months from the first day of the month eight months before `now`."""
    today = _day(now)
    total = today.year * 12 + today.month - 1 - 8
    first = today.replace(year=total // 12, month=total % 12 + 1, day=1)
    total += 12
    after = first.replace(year=total // 12, month=total % 12 + 1)
    return first, after - timedelta(days=1)


def _programme_step(clock, function, *, minutes=0, days=0, **kwargs):
    with transaction.atomic(), clock.at(minutes=minutes, days=days):
        programme = kwargs.get("programme")
        if programme is not None:
            kwargs["programme"] = Programme.objects.get(pk=programme.pk)
            kwargs["expected_revision"] = kwargs["programme"].revision
        return function(**kwargs)


def _programme(users, now, laboratory=None):
    """The example programme (see the module's docstring), only when none exists: its items by
    key, for the audits planned from them. {} when a programme exists already."""
    if Programme.objects.exists():
        return {}
    lead = users[LEAD]
    approver = users.get("demo_admin") or lead
    period_from, period_to = _period(now)
    clock = _Clock(now - timedelta(days=140), now)
    programme = _programme_step(
        clock,
        programme_services.create_programme,
        actor=lead,
        title="Internal audit programme",
        period_from=period_from,
        period_to=period_to,
        approach="Each audit is planned from an item below, by a lead auditor who does not work "
        "in the area. Horizontal audits check one process across the laboratory; a vertical audit "
        "follows one specimen from receipt to report. The quality manager plans the audits and "
        "reports their results to the laboratory director at each management review.",
    )
    items = {}
    for key, values in PROGRAMME_ITEMS.items():
        items[key] = _programme_step(
            clock,
            programme_services.add_item,
            minutes=10,
            actor=lead,
            programme=programme,
            laboratory=laboratory if key == "documents" else None,
            **values,
        )
    _programme_step(
        clock,
        programme_services.approve,
        days=1,
        actor=approver,
        programme=programme,
        reason="The planned coverage is sufficient.",
    )
    later = _Clock(now - timedelta(days=60), now)
    _programme_step(
        later,
        programme_services.add_item,
        actor=lead,
        programme=programme,
        **LATER_ITEM,
    )
    _programme_step(
        later,
        programme_services.approve,
        days=1,
        actor=approver,
        programme=programme,
        reason="The planned coverage is sufficient.",
    )
    return items


def seed_records(ctx):
    if Audit.objects.exists() or not modules.is_enabled(MODULE):
        return
    users = User.objects.in_bulk([AGENT, LEAD, TECH, MANAGER, "demo_admin"], field_name="username")
    lead = users.get(LEAD)
    if lead is None or "demo_admin" not in users:
        return
    now = timezone.now()
    with transaction.atomic(), happened_at(now - timedelta(days=130)):
        if not AuditSettings.objects.filter(pk=1).exists():
            services.save_settings(
                actor=lead,
                expected_revision=0,
                action_classes=ACTION_CLASSES,
                other_classes=OTHER_CLASSES,
            )
    # The story's tickets and the documents seeded in this run, by identity: never a record a
    # laboratory entered under the same number before the audits were seeded.
    documents = ctx.created.get("documents", {})
    tickets = ctx.created.get("requests", {})
    items = _programme(users, now, ctx.created.get("laboratory"))
    if (team := _team("accessioning")) and (manager := users.get(AGENT)):
        _closed_audit(users, now, team, manager, documents, items.get("reception"))
    if (team := _team("client-services")) and (manager := users.get(MANAGER)):
        _reported_audit(users, now, team, manager, items.get("complaints"))
    if (team := _team("technical")) and (manager := users.get(TECH)):
        _audit_in_progress(users, now, team, manager, documents, tickets, items.get("equipment"))
    if (team := _team("quality")) and (manager := users.get("demo_admin")):
        _planned_audit(users, now, team, manager, items.get("documents"))
    if ctx.fresh_demo and tickets and not ExternalAssessment.objects.exists():
        _external_visit(lead, users[TECH], _day(now), ctx.created.get("laboratory"))


def _external_visit(lead, owner, today, laboratory):
    """A response the owner can follow from Due without changing the internal audit counts."""
    visit = assessment_services.create_assessment(
        actor=lead,
        kind=ExternalAssessment.Kind.ACCREDITATION,
        body="Example Accreditation Council",
        visited_on=today - timedelta(days=12),
        laboratory=laboratory,
    )
    assessment_services.add_finding(
        actor=lead,
        assessment=visit,
        expected_revision=visit.revision,
        reference="EX-04",
        statement="Two service desk handover sheets give different out-of-hours contact times.",
        due_on=today + timedelta(days=9),
        owner=owner,
        plan="Update both sheets and confirm that the evening team has the current version.",
        reason="Record the finding from the visit report.",
    )


def _closed_audit(users, now, team, manager, documents, item=None):
    lead = users[LEAD]
    clock = _Clock(now - timedelta(days=125), now)
    audit = _plan(
        clock,
        lead,
        title="Specimen reception and labelling",
        areas="Specimen reception, main site",
        processes="Receipt, accessioning and labelling of specimens",
        requirements="Procedure SOP-REC-001 Specimen receipt; procedure SOP-REC-004 Labelling",
        criteria="The laboratory's specimen receipt and labelling procedures, and its quality "
        "manual section on sample handling.",
        days=3,
        length=0,
        team=team,
        manager=manager,
        item=item,
    )
    questions = _questions(
        clock,
        lead,
        audit,
        [
            "Are specimens checked against the requisition on receipt?",
            "Do labels carry the collection time recorded on the requisition?",
            "Are rejected specimens recorded with the reason and the client told?",
            "Is the receipt log complete for the sampled day?",
        ],
        reference="SOP-REC-001, SOP-REC-004",
    )
    _step(
        clock,
        services.state_independence,
        days=3,
        actor=lead,
        audit=audit,
        reason="The work selected is outside my responsibilities.",
    )
    _step(
        clock,
        services.start,
        minutes=5,
        actor=lead,
        audit=audit,
        reason="The audit team is ready to begin.",
    )
    accession = _examine_record(
        clock,
        lead,
        audit,
        "accession",
        "ACC-TEST-000307",
        "Sampled accession, label checked",
        "Label compared with the requisition's collection time.",
    )
    _examine(
        clock,
        lead,
        audit,
        "document",
        _document_number(documents, "FRM-SR-004"),
        "The rejections of the sampled day, compared with the tickets that told the clients.",
    )
    _answer(clock, lead, audit, questions[0], Answer.CONFORMING, "Ten requisitions checked.")
    _answer(
        clock,
        lead,
        audit,
        questions[1],
        Answer.FINDING,
        "Two of ten labels sampled showed the receipt time instead of the collection time.",
    )
    _answer(clock, lead, audit, questions[2], Answer.CONFORMING, "Three rejections, all recorded.")
    _answer(
        clock,
        lead,
        audit,
        questions[3],
        Answer.OBSERVATION,
        "Complete, but two entries were added the next morning.",
    )
    labels = _finding(
        clock,
        lead,
        audit,
        statement="Specimen labels showed the receipt time instead of the collection time.",
        finding_class="Minor nonconformity",
        requirement="SOP-REC-004 section 5: the label carries the collection time from the "
        "requisition.",
        # An accession by its number only where this seed listed it as examined, never one it did
        # not create.
        evidence="Two of the ten accessions sampled, ACC-TEST-000307 among them."
        if accession is not None
        else "Two of the ten accessions sampled.",
        respond_by=_day(clock.moment) + timedelta(days=30),
        question=questions[1],
    )
    log = _finding(
        clock,
        lead,
        audit,
        statement="Receipt log entries were sometimes completed the next morning.",
        finding_class="Observation",
        requirement="SOP-REC-001 section 7: entries made at receipt.",
        evidence="Two late entries on the sampled day.",
        question=questions[3],
    )
    _step(
        clock,
        services.prepare_report,
        minutes=60,
        actor=lead,
        audit=audit,
        summary="Reception follows its procedures, apart from collection times on labels, which "
        "the labelling nonconformance already addresses. Late log entries are worth watching.",
        reason="The team has completed its review.",
    )
    _step(
        clock,
        services.sign_report,
        minutes=5,
        actor=users["demo_admin"],
        audit=audit,
        reason="The findings support the report.",
    )
    labelling = Nonconformance.objects.filter(
        title="Specimen labels printed with the wrong collection time"
    ).first()
    _link(clock, manager, audit, labels, labelling.number if labelling else "")
    _step(
        clock,
        services.acknowledge,
        days=1,
        actor=manager,
        audit=audit,
        reason="I have reviewed the approved report.",
    )
    if labels is not None and _linked(labels):
        _step(
            clock,
            services.close_finding,
            days=20,
            actor=lead,
            audit=audit,
            finding=labels,
            note="The label template now prints the collection time from the requisition. "
            "Checked ten labels from last week: all correct.",
            reason="The correction has been checked.",
        )
    if log is None or not _linked(log):
        return
    _step(
        clock,
        services.close_finding,
        minutes=10,
        actor=lead,
        audit=audit,
        finding=log,
        note="Raised at the team meeting; the next month's log checked: entries made at receipt.",
        reason="The correction has been checked.",
    )


def _examine(clock, lead, audit, kind, number, note, days=0):
    """List a seeded record as examined by its number, when it is there and its module is on (a
    laboratory that switched one off keeps its choice)."""
    module = {"quality": "nonconformance", "document": "documents"}.get(kind)
    if not number or (module and not modules.is_enabled(module)):
        return None
    return _step(
        clock,
        services.add_examined,
        minutes=0 if days else 10,
        days=days,
        actor=lead,
        audit=audit,
        kind=kind,
        number=number,
        note=note,
        reason="Support the audit conclusions.",
    )


def _examine_record(clock, lead, audit, record_type, identifier, label, note):
    """List a record of the example LIS as examined, when the seed's systems are there and the
    seed creates its link: never one a laboratory entered (a link is found by its system, type,
    scheme and identifier and kept as it is), decided under the system's lock (only_new). An
    example the service refuses, such as one whose system was retired meanwhile, is left out and
    the seed goes on (None)."""
    system = ExternalSystem.objects.filter(key="lis", is_active=True).first()
    if system is None:
        return None
    try:
        return _step(
            clock,
            services.link_examined_record,
            minutes=10,
            actor=lead,
            audit=audit,
            system=system,
            record_type=record_type,
            identifier=identifier,
            display_label=label,
            note=note,
            only_new=True,
            reason="Cite the external evidence.",
        )
    except ValidationError:
        return None


def _document_number(documents, number):
    """The number of the document this run seeded under `number`, or None."""
    document = documents.get(number)
    return document.number if document is not None else None


def _story_ticket(tickets, key, moment):
    """The number of the story's ticket `key`, when it is in an ordinary category (every staff
    role can open it) and was raised by `moment`; None otherwise."""
    ticket = tickets.get(key)
    if ticket is None:
        return None
    ticket = ServiceRequest.objects.select_related("category").filter(pk=ticket.pk).first()
    if ticket is None or ticket.category.is_restricted or ticket.created_at > moment:
        return None
    return ticket.number


def _equipment_log():
    """A one-page synthetic temperature log of one refrigerator for a sampled month."""
    return text_pdf(
        [
            "Refrigerator R2 - daily temperature record (synthetic example)",
            "Acceptable range: 2.0 to 8.0 C. One reading each working day.",
            "",
            "Day 1   4.2 C   Day 2   4.5 C   Day 3   4.1 C",
            "Day 6   4.4 C   Day 7   (no entry)   Day 8   4.3 C",
            "Day 9   4.6 C   Day 10  4.2 C   Day 13  (no entry)",
            "Day 14  4.0 C   Day 15  4.4 C   Day 16  4.5 C",
        ]
    )


def _linked(finding):
    return services.live_links(finding).exists() or not finding.needs_action


def _reported_audit(users, now, team, manager, item=None):
    lead = users[LEAD]
    clock = _Clock(now - timedelta(days=28), now)
    audit = _plan(
        clock,
        lead,
        title="Complaint handling and client communication",
        areas="Client services desk",
        processes="Logging, reviewing and answering complaints; telling clients about late results",
        requirements="Procedure SOP-CS-002 Complaints; procedure SOP-CS-005 Client notices",
        criteria="The laboratory's complaint and client notice procedures.",
        days=4,
        length=1,
        team=team,
        manager=manager,
        item=item,
    )
    questions = _questions(
        clock,
        lead,
        audit,
        [
            "Is each complaint recorded with the decision and who reviewed it?",
            "Are clients told when results will be late, as the procedure says?",
            "Are complaint trends looked at each month?",
        ],
        reference="SOP-CS-002, SOP-CS-005",
    )
    _step(
        clock,
        services.state_independence,
        days=4,
        actor=lead,
        audit=audit,
        reason="No other auditor is trained for this area this quarter. I did not sample "
        "complaints I reviewed myself.",
    )
    _step(
        clock,
        services.start,
        minutes=5,
        actor=lead,
        audit=audit,
        reason="The audit team is ready to begin.",
    )
    _answer(clock, lead, audit, questions[0], Answer.CONFORMING, "Eight complaints sampled.")
    _answer(
        clock,
        lead,
        audit,
        questions[1],
        Answer.FINDING,
        "One clinic was not told about late results on two occasions.",
    )
    _answer(
        clock,
        lead,
        audit,
        questions[2],
        Answer.OBSERVATION,
        "Done, but the counts are not kept with the monthly review.",
    )
    late = _finding(
        clock,
        lead,
        audit,
        statement="A clinic was not told about late results on two occasions.",
        finding_class="Minor nonconformity",
        requirement="SOP-CS-005 section 3: clients are told before the promised time passes.",
        evidence="Tickets of the sampled month for the clinic; courier records of the same days.",
        # Two weeks from the day it is recorded, about ten days ago at the reset: still open,
        # so its response is overdue.
        respond_in_days=14,
        question=questions[1],
    )
    _finding(
        clock,
        lead,
        audit,
        statement="Monthly complaint counts could be kept with the management review records.",
        finding_class="Opportunity for improvement",
        requirement="Quality manual section 9: inputs to management review.",
        evidence="The last three monthly reviews.",
        question=questions[2],
    )
    _step(
        clock,
        services.prepare_report,
        minutes=90,
        actor=lead,
        audit=audit,
        summary="Complaints are recorded and reviewed as the procedure says. Clients were not "
        "always told about late results; the courier CAPA already covers the cause.",
        reason="The team has completed its review.",
    )
    _step(
        clock,
        services.sign_report,
        minutes=5,
        actor=users["demo_admin"],
        audit=audit,
        reason="The findings support the report.",
    )
    courier = (
        Capa.objects.filter(
            title="Courier pickup changes reach the laboratory", status=CapaStatus.IMPLEMENTING
        ).first()
        or Capa.objects.exclude(status=CapaStatus.CLOSED).first()
    )
    _link(clock, lead, audit, late, courier.number if courier else "")


def _audit_in_progress(users, now, team, manager, documents, tickets, item=None):
    lead = users[LEAD]
    clock = _Clock(now - timedelta(days=9), now)
    audit = _plan(
        clock,
        lead,
        title="Equipment records in the technical area",
        areas="Technical area, analyser room",
        processes="Maintenance and temperature records of analysers and refrigerators",
        requirements="Procedure SOP-EQ-003 Equipment maintenance",
        criteria="The laboratory's equipment procedures and the manufacturers' instructions.",
        days=7,
        length=2,
        team=team,
        manager=manager,
        item=item,
    )
    questions = _questions(
        clock,
        lead,
        audit,
        [
            "Is a maintenance record kept for each analyser?",
            "Are refrigerator temperatures recorded each working day?",
            "Are out-of-range temperatures followed by a recorded action?",
            "Is equipment out of use labelled as such?",
        ],
        reference="SOP-EQ-003",
    )
    _step(
        clock,
        services.state_independence,
        days=6,
        actor=lead,
        audit=audit,
        reason="The work selected is outside my responsibilities.",
    )
    _step(
        clock,
        services.start,
        minutes=5,
        actor=lead,
        audit=audit,
        reason="The audit team is ready to begin.",
    )
    _examine(
        clock,
        lead,
        audit,
        "document",
        _document_number(documents, "SOP-CHEM-012"),
        "The calibration checks the procedure asks for, compared with the analyser's record.",
    )
    _step(
        clock,
        services.add_files,
        minutes=15,
        actor=lead,
        audit=audit,
        description="Temperature record of refrigerator R2 for the sampled month",
        files=[inspect_bytes("refrigerator-r2-temperature-record.pdf", _equipment_log())],
        reason="Keep the supporting evidence.",
    )
    _answer(clock, lead, audit, questions[0], Answer.CONFORMING, "Records for all four analysers.")
    _answer(
        clock,
        lead,
        audit,
        questions[1],
        Answer.FINDING,
        "Two working days missing on one refrigerator in the sampled month.",
    )
    _finding(
        clock,
        lead,
        audit,
        statement="Refrigerator temperatures were not recorded on two working days.",
        finding_class="Minor nonconformity",
        requirement="SOP-EQ-003 section 4: temperatures recorded each working day.",
        evidence="Temperature log of refrigerator R2 for the sampled month.",
        respond_by=_day(now) + timedelta(days=30),
        question=questions[1],
    )
    # Listed last, by now: the story's recollection ticket was raised during the audit.
    _examine(
        clock,
        lead,
        audit,
        "ticket",
        _story_ticket(tickets, "recollection", now - timedelta(minutes=1)),
        "A specimen of the sampled month that needed recollection: its storage was checked "
        "against the refrigerator's record of that day.",
        days=30,
    )


def _planned_audit(users, now, team, manager, item=None):
    lead = users[LEAD]
    clock = _Clock(now - timedelta(days=2), now)
    audit = _plan(
        clock,
        lead,
        title="Document control and records",
        areas="Quality office",
        processes="Approval, issue and withdrawal of controlled documents; keeping records",
        requirements="Procedure SOP-QA-001 Document control",
        criteria="The laboratory's document control procedure and its quality manual.",
        days=30,
        length=1,
        team=team,
        manager=manager,
        item=item,
    )
    _questions(
        clock,
        lead,
        audit,
        [
            "Is each procedure in use the approved version in effect?",
            "Are withdrawn versions kept and marked as withdrawn?",
            "Are records kept for the period the laboratory set?",
        ],
        reference="SOP-QA-001",
    )
