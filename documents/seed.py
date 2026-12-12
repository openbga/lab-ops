"""Demonstration data for controlled documents (core.seeding): the module switched on,
demo_technical given the capabilities that approve documents, and synthetic documents
at different steps, written through the audited services as if each step had happened on its day.
The laboratory director is left for the demonstration's administrator to name: the profile's own
seed (seed_demo) records its contacts only on a profile never changed. demo_supervisor, who
manages documents by role, can take a version through every step; demo_technical approves the
procedure waiting in review. Three documents have a review period: the procedure's review found a
revision needed (the version in review answers it), the policy was revised after its review, and
the form's review is overdue.

Reading: the procedures are assigned to the Technical team, the privacy policy to Client services
and Quality, and the rejection log to Accessioning, each before its first version took effect. The
analyser's operator's manual is assigned to the Technical staff role: nobody is asked yet, because
no version of it is in effect.
Some people acknowledged the versions in effect; the privacy policy's second version still waits for
demo_client_services and demo_account_manager, whose request on its first version lapsed, and the
retired urine culture procedure's request lapsed with it.

Every file is a one-page synthetic PDF (documents.sample) that names itself a demonstration
document. Nothing here is a laboratory's real procedure.
"""

import itertools
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from unittest import mock

from django.contrib.auth.models import Permission
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from attachments.inspection import inspect_bytes
from core import modules
from core.audit import record_event
from core.models import LabModule
from teams.models import Team

from . import reading, services
from .models import Document, ReviewOutcome
from .sample import text_pdf

MODULE = services.MODULE
MANAGER = "demo_supervisor"
APPROVER = "demo_technical"
APPROVER_CAPABILITIES = (
    "approve_procedures",
    "approve_policies",
    "approve_forms",
    "approve_external_documents",
    "approve_client_instructions",
)


def seed_setup(ctx):
    """Switch the module on once. A laboratory that has switched it since keeps its choice."""
    if LabModule.objects.filter(key=MODULE).exists():
        return
    modules.set_enabled(
        actor=User.objects.get(username="demo_admin"),
        key=MODULE,
        enabled=True,
        expected_revision=0,
        reason="Demonstration: the example laboratory controls its documents here.",
    )


def grant_approver(*, fresh_demo):
    """The approval capabilities for demo_technical, each audited like an admin grant, in one
    transaction that takes the seed's lock first (core.demo.hold_seed_lock)."""
    from core.demo import hold_seed_lock

    with transaction.atomic():
        hold_seed_lock()
        holder = User.objects.filter(username=APPROVER).first()
        admin = User.objects.filter(username="demo_admin").first()
        if holder is None or admin is None:  # a seed step run on its own
            return
        for codename in APPROVER_CAPABILITIES:
            if codename == "approve_client_instructions" and not fresh_demo:
                continue
            permission = Permission.objects.get(
                codename=codename, content_type__app_label="accounts", content_type__model="user"
            )
            if holder.user_permissions.filter(pk=permission.pk).exists():
                continue
            holder.user_permissions.add(permission)
            record_event(
                actor=admin,
                action="account.capability_granted",
                obj=holder,
                after={"capability": codename},
                reason="Demonstration seed: technical staff approve controlled documents",
            )


@contextmanager
def _on(day, hour=10):
    """Run the services as if it were `hour` o'clock on `day` (the deployment's calendar), a
    microsecond later at each reading, so the events of one step keep their order."""
    moment = timezone.make_aware(datetime.combine(day, time(hour)), timezone.get_default_timezone())
    ticks = itertools.count()
    with mock.patch(
        "django.utils.timezone.now",
        side_effect=lambda: moment + timedelta(microseconds=next(ticks)),
    ):
        yield


def _fresh(document):
    return Document.objects.get(pk=document.pk)


def _file(number, title, label):
    guidance = []
    if number == "CLI-DESK-001":
        guidance = [
            "",
            "Open Technical support from the service menu.",
            "Describe the page and the help you need. Leave out sensitive information.",
            "Save the ticket number and use the same ticket to follow up.",
        ]
    data = text_pdf(
        [
            f"{number}  {title}",
            f"Version {label}",
            "",
            "Synthetic demonstration document of the OpenBGA Lab Ops example laboratory.",
            "It is not a procedure of any real laboratory and must not be used as one.",
            *guidance,
        ]
    )
    return inspect_bytes(f"{number}-v{label}.pdf", data)


def _version(
    manager,
    approver,
    document,
    label,
    summary,
    *,
    uploaded,
    sent=None,
    approved=None,
    effective=None,
):
    """Upload a version on `uploaded` and take it as far as the days given: sent for approval,
    approved (signed by `approver`) and effective from `effective`."""
    with _on(uploaded):
        document = _fresh(document)
        version = services.add_version(
            actor=manager,
            document=document,
            label=label,
            change_summary=summary,
            upload=_file(document.number, document.title, label),
            expected_revision=document.revision,
        )
    if sent is None:
        return version
    with _on(sent):
        document = _fresh(document)
        services.submit_version(
            actor=manager,
            document=document,
            version_id=version.pk,
            reason="The draft is ready for the laboratory approver.",
            expected_revision=document.revision,
        )
    if approved is None:
        return version
    with _on(approved, hour=14):
        document = _fresh(document)
        services.approve_version(
            actor=approver,
            document=document,
            version_id=version.pk,
            reason="Checked the document and its change summary.",
            expected_revision=document.revision,
        )
    if effective is None:
        return version
    with _on(approved, hour=15):
        document = _fresh(document)
        services.schedule_version(
            actor=manager,
            document=document,
            version_id=version.pk,
            effective_from=effective,
            reason="Set the date the laboratory starts using this version.",
            expected_revision=document.revision,
        )
    return version


def _period(manager, document, months, reason, day):
    """Set the document's review period on `day`."""
    with _on(day, hour=11):
        document = _fresh(document)
        services.set_review_period(
            actor=manager,
            document=document,
            review_months=months,
            reason=reason,
            expected_revision=document.revision,
        )


def _review(approver, document, version, outcome, note, day):
    """Review `version`, in effect on `day`, signed by `approver`."""
    with _on(day, hour=12):
        document = _fresh(document)
        services.review_version(
            actor=approver,
            document=document,
            version_id=version.pk,
            outcome=outcome,
            note=note,
            reason="Complete the periodic review of the version in use.",
            expected_revision=document.revision,
        )


def _assign(manager, document, team, day):
    """Assign `document` for reading to `team` on `day`."""
    if team is None:
        return
    with _on(day, hour=9):
        document = _fresh(document)
        reading.assign(
            actor=manager,
            document=document,
            expected_revision=document.revision,
            team=team,
            reason="The team uses this procedure in its work.",
        )


def _assign_role(manager, document, role, day):
    """Assign `document` for reading to the laboratory role `role` on `day`, at 11 o'clock (after
    a document created and a version uploaded that day)."""
    with _on(day, hour=11):
        document = _fresh(document)
        reading.assign(
            actor=manager,
            document=document,
            expected_revision=document.revision,
            role=role,
            reason="This role uses the instructions in the manual.",
        )


def _acknowledge(username, document, version, day):
    """`username` acknowledges `version`, in effect on `day`, when they are asked to read it."""
    person = User.objects.filter(username=username).first()
    if person is None or not reading.own_request(person, version):
        return
    with _on(day, hour=13):
        reading.acknowledge(
            actor=person,
            document=document,
            version_id=version.pk,
            reason="Read the version before using the procedure.",
        )


def _document(manager, team, number, title, doc_type, day, *, laboratory=None):
    with _on(day, hour=9):
        return services.create_document(
            actor=manager,
            number=number,
            title=title,
            doc_type=doc_type,
            owner_team=team,
            laboratory=laboratory,
        )


def _client_instruction(manager, approver, admin, team, day):
    from request_forms.models import RequestTemplate
    from request_forms.services import update_template

    instruction = _document(
        manager, team, "CLI-DESK-001", "Contacting the service desk", "client_instruction", day(35)
    )
    _version(
        manager,
        approver,
        instruction,
        "1",
        "Explain how to ask for help with the portal.",
        uploaded=day(34),
        sent=day(33),
        approved=day(32),
        effective=day(31),
    )
    # Only run for the fresh demonstration's own preset, never a reused key.
    template = RequestTemplate.objects.filter(key="technical-support", preset="all").first()
    if template:
        update_template(
            actor=admin,
            template_id=template.pk,
            expected_revision=template.revision,
            reason="Offer the approved support guide on the example ticket form.",
            instruction=instruction,
        )
    return instruction


def seed_records(ctx):
    if Document.objects.exists() or not modules.is_enabled(MODULE):
        return
    users = User.objects.in_bulk([MANAGER, APPROVER, "demo_admin"], field_name="username")
    if len(users) < 3:  # a seed step run on its own, without every demonstration account
        return
    grant_approver(fresh_demo=ctx.fresh_demo)
    manager, approver = users[MANAGER], users[APPROVER]
    approver = User.objects.get(pk=approver.pk)  # with the grants just given
    teams = {team.slug: team for team in Team.objects.filter(is_active=True)}
    technical = teams.get("technical") or teams.get("quality")
    quality = teams.get("quality") or technical
    accessioning = teams.get("accessioning") or quality
    client_services = teams.get("client-services")
    if technical is None:
        return
    today = ctx.day or services.laboratory_today()
    day = lambda days: today - timedelta(days=days)  # noqa: E731

    glucose = _document(
        manager,
        technical,
        "SOP-CHEM-012",
        "Glucose on the chemistry analyser",
        "procedure",
        day(210),
    )
    _assign(manager, glucose, technical, day(209))
    glucose_first = _version(
        manager,
        approver,
        glucose,
        "1",
        "First issue.",
        uploaded=day(210),
        sent=day(209),
        approved=day(205),
        effective=day(200),
    )
    _acknowledge(APPROVER, glucose, glucose_first, day(197))
    _period(
        manager,
        glucose,
        24,
        "The laboratory reviews its technical procedures every two years.",
        day(199),
    )
    _review(
        approver,
        glucose,
        glucose_first,
        ReviewOutcome.REVISION_NEEDED,
        "Section 6 lacks calibration verification after a reagent lot change, and the critical "
        "value list belongs in POL-CRIT-002.",
        day(6),
    )
    _version(
        manager,
        approver,
        glucose,
        "2",
        "Section 6: calibration verification after every reagent lot change. Section 9: "
        "the critical value list moves to POL-CRIT-002.",
        uploaded=day(3),
        sent=day(2),
    )

    privacy = _document(
        manager,
        quality,
        "POL-PRIV-001",
        "Privacy of client and patient information",
        "policy",
        day(400),
    )
    _assign(manager, privacy, client_services, day(399))
    _assign(manager, privacy, quality, day(399))
    privacy_first = _version(
        manager,
        approver,
        privacy,
        "1",
        "First issue.",
        uploaded=day(400),
        sent=day(399),
        approved=day(398),
        effective=day(390),
    )
    _acknowledge(MANAGER, privacy, privacy_first, day(388))
    _acknowledge("demo_client_services", privacy, privacy_first, day(385))
    _period(manager, privacy, 12, "The laboratory reviews its policies every year.", day(389))
    _review(
        approver,
        privacy,
        privacy_first,
        ReviewOutcome.REVISION_NEEDED,
        "Requests from clients' own patients are not covered.",
        day(45),
    )
    privacy_second = _version(
        manager,
        approver,
        privacy,
        "2",
        "Adds the handling of requests from clients' own patients.",
        uploaded=day(40),
        sent=day(38),
        approved=day(35),
        effective=day(30),
    )
    _acknowledge(MANAGER, privacy, privacy_second, day(28))

    rejection = _document(
        manager,
        accessioning,
        "FRM-SR-004",
        "Specimen rejection log",
        "form",
        day(300),
    )
    _assign(manager, rejection, accessioning, day(299))
    rejection_first = _version(
        manager,
        approver,
        rejection,
        "1",
        "First issue.",
        uploaded=day(300),
        sent=day(299),
        approved=day(298),
        effective=day(295),
    )
    _acknowledge("demo_client_services", rejection, rejection_first, day(290))
    # Nine months from day(295): its review is overdue on every day the demonstration is reset.
    _period(
        manager,
        rejection,
        9,
        "Forms in daily use at reception are reviewed every nine months.",
        day(294),
    )

    manual = _document(
        manager,
        technical,
        "EXT-ANA-002",
        "Chemistry analyser operator's manual (manufacturer's)",
        "external",
        day(1),
        laboratory=ctx.created.get("laboratory"),
    )
    _version(
        manager,
        approver,
        manual,
        "7.3",
        "The manufacturer's current edition, as received.",
        uploaded=day(1),
    )
    _assign_role(manager, manual, "technical", day(1))

    culture = _document(
        manager,
        technical,
        "SOP-MIC-003",
        "Manual urine culture",
        "procedure",
        day(500),
    )
    _assign(manager, culture, technical, day(499))
    _version(
        manager,
        approver,
        culture,
        "1",
        "First issue.",
        uploaded=day(500),
        sent=day(499),
        approved=day(497),
        effective=day(495),
    )
    with _on(day(30), hour=16):
        culture = _fresh(culture)
        services.retire_document(
            actor=manager,
            document=culture,
            retired_on=day(30),
            reason="The laboratory refers urine cultures to its reference laboratory.",
            expected_revision=culture.revision,
        )
    # For a later seed to use by identity (core.seeding.SeedContext.created), not by a number a
    # laboratory may have used for a document of its own.
    ctx.created["documents"] = {
        document.number: document for document in (glucose, privacy, rejection, manual, culture)
    }
    if ctx.fresh_demo:
        instruction = _client_instruction(
            manager, approver, users["demo_admin"], client_services or quality, day
        )
        ctx.created["documents"][instruction.number] = instruction

        from .changes.seed import seed_changes

        seed_changes(admin=users["demo_admin"], supervisor=manager, policy=privacy)
