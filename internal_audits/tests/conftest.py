"""Fixtures for the internal audits tests: staff of each role, a portal account, the module
switched on, a team and a helper that plans an audit. All data is synthetic."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.utils import timezone

from accounts.models import User
from accounts.roles import AUDIT_CAPABILITY
from clients.models import Client
from core.models import LabModule
from internal_audits import services
from internal_audits.models import Audit
from teams.models import Team

PASSWORD = "test-password-729!"


@pytest.fixture(autouse=True)
def quick_password_hasher(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


def grant_audit(user):
    """Give `user` Can conduct internal audits directly."""
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=AUDIT_CAPABILITY)
    )
    return user


@pytest.fixture
def modules_on(db):
    LabModule.objects.create(key="internal_audits", is_enabled=True, revision=1)
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)


@pytest.fixture
def sup(make_user):
    return make_user("sup", "supervisor")


@pytest.fixture
def sup2(make_user):
    return make_user("sup2", "supervisor")


@pytest.fixture
def aud(make_user):
    """Technical staff holding the capability."""
    return grant_audit(make_user("aud", "technical"))


@pytest.fixture
def aud2(make_user):
    return grant_audit(make_user("aud2", "client_services"))


@pytest.fixture
def tech(make_user):
    return make_user("tech", "technical")


@pytest.fixture
def agent(make_user):
    return make_user("agent", "client_services")


@pytest.fixture
def manager(make_user):
    return make_user("manager", "account_manager")


@pytest.fixture
def admin(make_user):
    return make_user("admin", "admin")


@pytest.fixture
def no_role(make_user):
    return make_user("norole")


@pytest.fixture
def portal(make_user, db):
    clinic = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    return make_user("clinic_portal", client=clinic)


@pytest.fixture
def team(db):
    return Team.objects.create(slug="receiving", name="Receiving")


def today():
    return timezone.localdate()


def tomorrow():
    return today() + timedelta(days=1)


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


PLAN = dict(
    title="Receiving area audit",
    areas="Sample receiving bench and cold room.",
    processes="Receipt and labelling.",
    requirements="SOP-TEST-001",
    criteria="Own procedures and ISO 15189 clause 5.4.",
)


@pytest.fixture
def plan_args(team, manager):
    return dict(
        **PLAN,
        planned_from=today(),
        planned_to=today() + timedelta(days=2),
        team=team,
        manager=manager,
    )


@pytest.fixture
def make_audit(modules_on, plan_args, sup):
    """Plan an audit: created by `sup`; lead `sup` unless given."""

    def make(lead=None, auditors=(), creator=None, **extra):
        return services.create_audit(
            actor=creator or sup,
            **{**plan_args, "lead": lead or sup, "auditors": list(auditors), **extra},
        )

    return make


def go(fn, actor, audit, **kwargs):
    """Call a service with the audit's current revision."""
    return fn(
        actor=actor,
        audit=audit,
        expected_revision=Audit.objects.get(pk=audit.pk).revision,
        **kwargs,
    )


def prepare_and_sign(lead, audit, *, summary, signer=None, **kwargs):
    """Take the two steps through the domain services for tests needing a reported audit."""
    go(
        services.prepare_report,
        lead,
        audit,
        summary=summary,
        reason="The team has completed its review.",
    )
    if signer is None:
        signer, created = User.objects.get_or_create(username="audit_approver")
        if created:
            signer.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    return go(
        services.sign_report, signer, audit, **kwargs, reason="The findings support the report."
    )


@pytest.fixture
def allow_lead_signature(admin):
    """Where the ticket visibility of a non-supervisor lead matters, allow self-approval."""
    from core import signing_policy

    current = signing_policy.policy()
    new = signing_policy.values(current)
    new["independent_kinds"].remove("audit_report")
    signing_policy.save_policy(
        actor=admin,
        new=new,
        expected_revision=current.revision,
        reason="Synthetic test of the lead auditor's restricted ticket view.",
    )


# --- what was examined: running audit, tickets, documents, records in other systems -------------


@pytest.fixture
def docs_on(db):
    return LabModule.objects.create(key="documents", is_enabled=True, revision=1)


@pytest.fixture
def running(make_audit, aud, sup):
    """In progress: lead `sup`, other auditor `aud`, both have made their statement."""
    audit = make_audit(auditors=[aud])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    return go(services.start, sup, audit, reason="The audit team is ready to begin.")


@pytest.fixture
def quality_team(db):
    return Team.objects.create(slug="quality", name="Quality")


@pytest.fixture
def make_ticket(sup, quality_team, db):
    """A synthetic ticket raised by `sup`: in an ordinary category, or (restricted=True) in a
    restricted one that belongs to the Quality team."""
    from desk import services as desk_services
    from taxonomy.models import RequestCategory

    group = RequestCategory.objects.create(key="service", name="Service")

    def make(restricted=False, subject="Synthetic subject ALPHA"):
        key = "privacy" if restricted else "question"
        category = RequestCategory.objects.filter(
            key=key
        ).first() or RequestCategory.objects.create(
            key=key,
            name=key.title(),
            parent=group,
            is_restricted=restricted,
            default_team=quality_team if restricted else None,
        )
        return desk_services.create_request(
            actor=sup,
            category=category,
            subject=subject,
            first_entry_kind="note",
            first_entry_body="Synthetic entry.",
            channel="internal",
        )

    return make


@pytest.fixture
def make_document(make_user, team, docs_on):
    """A controlled document SOP-TEST-001; with effective=True one version in effect today."""
    from attachments.inspection import inspect_bytes
    from documents import services as doc_services
    from documents.sample import text_pdf

    boss = make_user("docs_boss", "supervisor")
    approver = make_user("docs_approver", "technical")
    approver.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="approve_procedures")
    )
    pdf = inspect_bytes("sop.pdf", text_pdf(["SOP-TEST-001", "Synthetic test document."]))

    def make(number="SOP-TEST-001", effective=True):
        from documents.models import Document

        document = doc_services.create_document(
            actor=boss,
            number=number,
            title="Synthetic procedure",
            doc_type="procedure",
            owner_team=team,
        )
        if not effective:
            return document
        version = doc_services.add_version(
            actor=boss,
            document=document,
            label="3",
            change_summary="Update the procedure under audit.",
            upload=pdf,
            expected_revision=document.revision,
        )
        for step, who, extra in (
            (doc_services.submit_version, boss, {}),
            (doc_services.approve_version, approver, {}),
            (doc_services.schedule_version, boss, {"effective_from": today()}),
        ):
            current = Document.objects.get(pk=document.pk)
            step(
                actor=who,
                document=current,
                version_id=version.pk,
                reason="Complete the procedure review.",
                expected_revision=current.revision,
                **extra,
            )
        return Document.objects.get(pk=document.pk)

    return make


@pytest.fixture
def lis(db):
    from links.models import ExternalSystem

    return ExternalSystem.objects.get_or_create(
        key="lis", defaults={"name": "Laboratory information system", "kind": "lis"}
    )[0]


@pytest.fixture
def planned_audit(make_audit, aud):
    return make_audit(auditors=[aud])


@pytest.fixture
def reported_audit(running, aud, sup, make_ticket):
    """Signed: one ticket and one file listed before the report."""
    from attachments.inspection import inspect_bytes

    go(
        services.add_examined,
        aud,
        running,
        kind="ticket",
        number=make_ticket().number,
        note="Looked at it.",
        reason="Support the audit conclusions.",
    )
    go(
        services.add_files,
        aud,
        running,
        description="Balance log",
        files=[inspect_bytes("balance-log.txt", b"08:00 ok\n")],
        reason="Keep the supporting evidence.",
    )
    return prepare_and_sign(sup, running, summary="Receiving is in order.")


@pytest.fixture
def closed_audit(reported_audit, manager):
    audit = go(
        services.acknowledge, manager, reported_audit, reason="I have reviewed the approved report."
    )
    assert audit.status == "closed"
    return audit
