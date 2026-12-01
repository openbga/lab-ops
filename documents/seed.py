"""Demonstration data for controlled documents (core.seeding): the module switched on, the
laboratory director named in the profile, demo_technical given the four capabilities that approve
documents, and five synthetic documents at different steps, written through the audited services
as if each step had happened on its day. demo_supervisor, who manages documents by role, can take a
version through every step; demo_technical approves the procedure waiting in review.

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
from core import lab_profile, modules
from core.audit import record_event
from core.models import LabContact, LabModule
from teams.models import Team

from . import services
from .models import Document
from .sample import text_pdf

MODULE = services.MODULE
MANAGER = "demo_supervisor"
APPROVER = "demo_technical"
APPROVER_CAPABILITIES = (
    "approve_procedures",
    "approve_policies",
    "approve_forms",
    "approve_external_documents",
)
DIRECTOR_NAME = "Demo Technical staff"
DIRECTOR_TITLE = "Laboratory director (demonstration)"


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


def grant_approver():
    """The four approval capabilities for demo_technical, each audited like an admin grant, in one
    transaction that takes the seed's lock first (core.demo.hold_seed_lock)."""
    from core.demo import hold_seed_lock

    with transaction.atomic():
        hold_seed_lock()
        holder = User.objects.filter(username=APPROVER).first()
        admin = User.objects.filter(username="demo_admin").first()
        if holder is None or admin is None:  # a seed step run on its own
            return
        for codename in APPROVER_CAPABILITIES:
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


def _name_director(admin):
    if LabContact.objects.filter(kind=LabContact.Kind.DIRECTOR).exists():
        return
    lab_profile.save_contact(
        actor=admin,
        kind=LabContact.Kind.DIRECTOR,
        values={"name": DIRECTOR_NAME, "title": DIRECTOR_TITLE, "email": "", "phone": ""},
        expected_revision=0,
        reason="Demonstration seed: the laboratory director",
    )


@contextmanager
def _on(day, hour=10):
    """Run the services as if it were `hour` o'clock on `day` (the deployment's calendar), a
    microsecond later at each reading, so the events of one step keep their order."""
    moment = timezone.make_aware(datetime.combine(day, time(hour)))
    ticks = itertools.count()
    with mock.patch(
        "django.utils.timezone.now",
        side_effect=lambda: moment + timedelta(microseconds=next(ticks)),
    ):
        yield


def _fresh(document):
    return Document.objects.get(pk=document.pk)


def _file(number, title, label):
    data = text_pdf(
        [
            f"{number}  {title}",
            f"Version {label}",
            "",
            "Synthetic demonstration document of the OpenBGA Lab Ops example laboratory.",
            "It is not a procedure of any real laboratory and must not be used as one.",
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
            expected_revision=document.revision,
        )
    return version


def _document(manager, team, number, title, doc_type, day):
    with _on(day, hour=9):
        return services.create_document(
            actor=manager, number=number, title=title, doc_type=doc_type, owner_team=team
        )


def seed_records(ctx):
    if Document.objects.exists() or not modules.is_enabled(MODULE):
        return
    users = User.objects.in_bulk([MANAGER, APPROVER, "demo_admin"], field_name="username")
    if len(users) < 3:  # a seed step run on its own, without every demonstration account
        return
    grant_approver()
    manager, approver, admin = users[MANAGER], users[APPROVER], users["demo_admin"]
    _name_director(admin)
    approver = User.objects.get(pk=approver.pk)  # with the grants just given
    teams = {team.slug: team for team in Team.objects.filter(is_active=True)}
    technical = teams.get("technical") or teams.get("quality")
    quality = teams.get("quality") or technical
    accessioning = teams.get("accessioning") or quality
    if technical is None:
        return
    today = ctx.day or timezone.localdate()
    day = lambda days: today - timedelta(days=days)  # noqa: E731

    glucose = _document(
        manager,
        technical,
        "SOP-CHEM-012",
        "Glucose on the chemistry analyser",
        "procedure",
        day(210),
    )
    _version(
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
    _version(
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
    _version(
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

    rejection = _document(
        manager,
        accessioning,
        "FRM-SR-004",
        "Specimen rejection log",
        "form",
        day(300),
    )
    _version(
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

    manual = _document(
        manager,
        technical,
        "EXT-ANA-002",
        "Chemistry analyser operator's manual (manufacturer's)",
        "external",
        day(1),
    )
    _version(
        manager,
        approver,
        manual,
        "7.3",
        "The manufacturer's current edition, as received.",
        uploaded=day(1),
    )

    culture = _document(
        manager,
        technical,
        "SOP-MIC-003",
        "Manual urine culture",
        "procedure",
        day(500),
    )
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
