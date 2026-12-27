import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import CAPABILITIES, ROLES, has_capability, has_role
from agreements.models import Agreement, Supplier
from approvals.models import Attempt, State
from audit_review.seed import UNUSED_USERNAME
from checklists.models import ChecklistRun, Outcome
from checklists.onboarding.models import OnboardingRun
from client_notices.models import Notice
from clients.approvers import awaiting_decision
from clients.models import Client, ClientContact
from clients.services import set_portal_access
from continuity.models import Disruption, Exercise
from core import lab_profile, modules
from core.announcements import announcements_for, withdraw_announcement
from core.models import Announcement, AuditEvent, Lab, LabCertificate, LabModule
from documents.changes import selectors as changes
from documents.changes import signing as change_signing
from documents.changes.models import ChangeRecord, ChangeState
from equipment.models import Asset, Kind
from inventory import services as inventory
from inventory.models import Item, Movement, MovementKind
from jobs.actor import system_account_id
from jobs.models import NoticeStatus, NotSentReason
from training.declarations import signing as declaration_signing
from training.declarations.models import DeclarationAssignment, DeclarationResponse
from training.models import Review, TrainingRevision, TrainingType

SHARED = "synthetic-test-password-only"
ADMIN_ONLY = "separate-admin-password-only"


def check_inventory_examples():
    """The balances, alerts and history used in the Inventory walkthrough."""
    reader = User.objects.get(username="demo_technical")
    assert modules.is_enabled("inventory")
    assert inventory.can_read(reader) and not inventory.can_manage(reader)
    items = {item.code: item for item in inventory.annotated_items(reader)}
    assert set(items) == {"GLOVE-M", "LABEL-01", "LINER-01", "WIPES-01"}
    gloves = items["GLOVE-M"]
    assert gloves.minimum == 4 and gloves.available == 6
    assert gloves.expiring and not gloves.low
    lot = gloves.lots.get(number="GL-042")
    assert list(lot.movements.order_by("revision").values_list("kind", "delta", "balance")) == [
        (MovementKind.RECEIPT, 10, 10),
        (MovementKind.ISSUE, -4, 6),
    ]
    labels = items["LABEL-01"]
    assert labels.low and labels.has_expired and labels.available == 3
    assert labels.lots.get(number="LB-108").balance == 8
    assert labels.lots.get(number="LB-109").balance == 3
    assert not items["WIPES-01"].lots.exists() and items["WIPES-01"].available == 0
    assert items["LINER-01"].available == Decimal("18.75")
    assert Movement.objects.get(kind=MovementKind.RECOUNT).reason
    assert not Movement.objects.exclude(actor__username="demo_supervisor").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("existing_group", [False, True])
def test_demo_seed_creates_synthetic_records_and_preserves_existing_data(
    monkeypatch, existing_group
):
    if existing_group:
        Group.objects.create(name="supervisor")
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)

    assert Lab.objects.get().name == "Example Reference Laboratory"
    assert set(Group.objects.values_list("name", flat=True)) == set(ROLES)
    for role in ROLES:
        user = User.objects.get(username=f"demo_{role}")
        assert has_role(user, role) and user.email.endswith("@example.invalid")
        assert user.client_id is None
    # Demonstration capabilities belong to named people. No role holds one.
    assert not Group.objects.filter(permissions__isnull=False).exists()
    holders = {
        (user.username, code)
        for user in User.objects.all()
        for code in CAPABILITIES
        if has_capability(user, code)
    }
    fresh_grants = {
        ("demo_technical", "approve_client_instructions"),
        ("demo_supervisor", "approve_validation_plans"),
        ("demo_supervisor", "approve_software_releases"),
    }
    assert holders == (set() if existing_group else fresh_grants) | {
        ("demo_supervisor", "view_patient_information"),
        ("demo_supervisor", "review_audit_records"),
        ("demo_client_services", "use_emergency_access"),
        # Only a fresh demonstration adds the portal publication grant above.
        ("demo_technical", "approve_procedures"),
        ("demo_technical", "approve_policies"),
        ("demo_technical", "approve_forms"),
        ("demo_technical", "approve_external_documents"),
    }

    organizations = {c.account_number: c for c in Client.objects.all()}
    assert set(organizations) == {
        "EXCLIN",
        "EXHS",
        "EXGEN",
        "EXREC",
        "EXFRT",
        "EXWATER",
        "EXMFG",
        "EXRES",
        "EXOLD",
    }
    assert [c.account_number for c in Client.objects.filter(is_active=False)] == ["EXOLD"]
    assert organizations["EXGEN"].parent == organizations["EXHS"]
    assert {code: client.contacts.count() for code, client in organizations.items()} == {
        "EXCLIN": 2,
        "EXHS": 0,
        "EXGEN": 2,
        "EXREC": 1,
        "EXFRT": 2,
        "EXWATER": 2,
        "EXMFG": 0,
        "EXRES": 1,
        "EXOLD": 0,
    }
    assert organizations["EXWATER"].sites.count() == 3
    assert all(
        contact.email.endswith(".example.invalid") or not contact.email
        for contact in ClientContact.objects.all()
    )
    portal = {
        u.username: u.client.account_number for u in User.objects.filter(client__isnull=False)
    }
    assert portal == {"demo_client": "EXCLIN", "demo_client_water": "EXWATER"}
    # Staff tell the two apart by name ("Logged by ..."): each is named after its client.
    names = {u.username: u.get_full_name() for u in User.objects.filter(client__isnull=False)}
    assert names == {
        "demo_client": "Demo Family Clinic",
        "demo_client_water": "Demo Water Authority",
    }
    # The clinic account decides for its organization in a fresh demo. The water account reads
    # one site and has no approval authority.
    clinic_user = User.objects.get(username="demo_client")
    whole = clinic_user.portal_access
    narrow = User.objects.get(username="demo_client_water").portal_access
    assert whole.whole_organization and not whole.sites.exists()
    assert not narrow.whole_organization
    assert [site.code for site in narrow.sites.all()] == ["NORTH"]
    assert not whole.approval_sites.exists() and not narrow.approval_sites.exists()
    assert not narrow.approve_organization and not organizations["EXCLIN"].allow_self_approval
    assert whole.approve_organization is not existing_group
    if existing_group:
        assert not Notice.objects.exists()
    else:
        recipients = Notice.objects.get().recipients
        assert recipients.count() == 2
        assert recipients.filter(acknowledgement__isnull=True).get().user == clinic_user
        assert (
            recipients.filter(
                delivery__message__status=NoticeStatus.NOT_SENT,
                delivery__message__not_sent_reason=NotSentReason.MAIL_OFF,
            ).count()
            == 2
        )
    client_asks = Attempt.objects.filter(slot__client_approval=True)
    if existing_group:
        assert not client_asks.exists()
        assert not awaiting_decision(clinic_user).exists()
    else:
        ask = client_asks.get(current__state=State.WAITING)
        assert ask.ticket.client_id == clinic_user.client_id
        assert ask.ticket.created_by.username == "demo_client_services"
        assert list(awaiting_decision(clinic_user)) == [ask.ticket]
        assert not awaiting_decision(narrow.user).exists()

        # Exercise a deliberate removal before rerunning the seed.
        whole = set_portal_access(
            actor=User.objects.get(username="demo_admin"),
            user_id=clinic_user.pk,
            expected_client_id=clinic_user.client_id,
            expected_revision=whole.revision,
            contact=whole.contact,
            whole_organization=True,
            reason="Remove the synthetic approval grant.",
        )
    # Time-limited grants (accounts.grant_ends): the site access and the supervisor's patient
    # information access end in 21 and 90 days respectively. Nothing else does.
    from datetime import timedelta

    from accounts import grant_ends
    from accounts.models import CapabilityEnd

    last_day = grant_ends.today() + timedelta(days=90)
    portal_last_day = grant_ends.today() + timedelta(days=21)
    assert not whole.ends_at and narrow.ends_at == grant_ends.end_of(portal_last_day)
    assert list(
        CapabilityEnd.objects.values_list("user__username", "permission__codename", "ends_at")
    ) == [("demo_supervisor", "view_patient_information", grant_ends.end_of(last_day))]
    end_set = AuditEvent.objects.get(action="account.capability_end_set")
    assert end_set.after == {
        "capability": "view_patient_information",
        "ends_at": grant_ends.iso(grant_ends.end_of(last_day)),
    }
    assert not any(has_role(u, *ROLES) for u in User.objects.filter(client__isnull=False))
    # Every record went through the audited services, as the account manager.
    created = AuditEvent.objects.filter(action="client.created")
    assert created.count() == 9
    assert {e.actor.username for e in created} == {"demo_account_manager"}
    assert AuditEvent.objects.filter(action="client.updated", reason__contains="seed").count() == 1
    assert AuditEvent.objects.filter(action="client_contact.added").count() == 10

    if existing_group:
        assert not LabModule.objects.filter(key="training").exists()
        assert not TrainingRevision.objects.exists()
        assert not ChangeRecord.objects.exists()
        assert not DeclarationAssignment.objects.exists()
        assert not ChecklistRun.objects.exists()
        assert not Disruption.objects.exists()
        assert not Exercise.objects.exists()
        assert not Supplier.objects.exists()
        assert not Agreement.objects.exists()
        assert not Asset.objects.exists()
        assert not LabModule.objects.filter(key="inventory").exists()
        assert not Item.objects.exists()
        assert not OnboardingRun.objects.exists()
    else:
        assert modules.is_enabled("training")
        check_inventory_examples()
        draft = ChangeRecord.objects.get(state=ChangeState.DRAFT)
        plan = changes.current_plan(draft)
        assert plan.approver.username == "demo_supervisor"
        assert plan.documents.get().document.number == "POL-PRIV-001"
        assert plan.training.get().topic == "Callback coverage"
        exception = ChangeRecord.objects.get(state=ChangeState.APPROVED)
        assert changes.current_plan(exception).deviation and change_signing.intact(exception)
        run = ChecklistRun.objects.get()
        assert run.template.person.username == "demo_technical"
        assert run.template.title == "Dispatch desk opening"
        asset = Asset.objects.get()
        assert asset.tag == "DISP-01" and asset.custodian.username == "demo_technical"
        assert asset.calibration_due_on and asset.maintenance_due_on
        maintenance = asset.events.get()
        assert maintenance.kind == Kind.MAINTENANCE
        assert asset.maintenance_due_on == maintenance.next_due_on
        assert Disruption.objects.get().notice == Notice.objects.get()
        assert Exercise.objects.get().scenario == "Desk rota exercise"
        supplier = Supplier.objects.get()
        assert supplier.name == "Example Dispatch Partners"
        assert supplier.agreements.get().files.get().extension == "txt"
        contract = Agreement.objects.get(client__account_number="EXCLIN")
        assert contract.review_due_on and contract.reviewer.username == "demo_supervisor"
        assert contract.files.count() == 1
        onboarding = OnboardingRun.objects.get()
        assert onboarding.client.account_number == "EXCLIN"
        assert (
            onboarding.steps.filter(assignee__username="demo_supervisor", outcome="").count() == 2
        )
        assert list(run.results.values_list("outcome", flat=True)) == [Outcome.FAILED, Outcome.DONE]
        assigned = DeclarationAssignment.objects.get(title="Dispatch impartiality")
        assert assigned.person.username == "demo_technical" and not assigned.responses.exists()
        response = DeclarationResponse.objects.get()
        assert response.assignment.title == "Client confidentiality"
        assert response.has_interest and not hasattr(response, "review")
        assert declaration_signing.intact(response)
        reviewed = Review.objects.get(revision__kind=TrainingType.PRIVACY)
        assert reviewed.revision.version.document.number == "POL-PRIV-001"
        assert not reviewed.revision.attendees.filter(person=reviewed.reviewer).exists()
        assert TrainingRevision.objects.filter(kind=TrainingType.GENERAL, review=None).exists()
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key="inventory",
            enabled=False,
            expected_revision=1,
            reason="Pause the example inventory.",
        )
        modules.set_enabled(
            actor=User.objects.get(username="demo_admin"),
            key="training",
            enabled=False,
            expected_revision=1,
            reason="Pause the synthetic training register.",
        )
    disruption_ids = set(Disruption.objects.values_list("pk", flat=True))
    exercise_ids = set(Exercise.objects.values_list("pk", flat=True))
    supplier_ids = set(Supplier.objects.values_list("pk", flat=True))
    agreement_ids = set(Agreement.objects.values_list("pk", flat=True))
    onboarding_ids = set(OnboardingRun.objects.values_list("pk", flat=True))
    asset_ids = set(Asset.objects.values_list("pk", flat=True))
    movements = list(Movement.objects.order_by("pk").values_list("pk", "balance"))
    run_ids = set(ChecklistRun.objects.values_list("pk", flat=True))
    declaration_ids = set(DeclarationAssignment.objects.values_list("pk", flat=True))
    change_ids = set(ChangeRecord.objects.values_list("pk", flat=True))
    training_revisions = set(TrainingRevision.objects.values_list("pk", flat=True))

    ask_ids = set(client_asks.values_list("pk", flat=True))
    grant_revision = whole.revision
    password_hash = User.objects.get(username="demo_supervisor").password
    organization = organizations["EXCLIN"]
    organization.notes = "Edited by the laboratory"
    organization.save()
    extra = Client.objects.create(name="Example Added Later")
    monkeypatch.setenv("DEMO_PASSWORD", "different-synthetic-test-password")
    call_command("seed_demo", verbosity=0)
    assert Notice.objects.count() == (0 if existing_group else 1)
    assert User.objects.get(username="demo_supervisor").password == password_hash
    whole.refresh_from_db()
    assert whole.revision == grant_revision and not whole.approve_organization
    assert set(client_asks.values_list("pk", flat=True)) == ask_ids
    organization.refresh_from_db()
    assert organization.notes == "Edited by the laboratory"
    assert set(Client.objects.values_list("pk", flat=True)) == {
        *(c.pk for c in organizations.values()),
        extra.pk,
    }
    assert ClientContact.objects.count() == 10
    assert AuditEvent.objects.filter(action="client.created").count() == 9
    assert not modules.is_enabled("training")
    assert not modules.is_enabled("inventory")
    assert list(Movement.objects.order_by("pk").values_list("pk", "balance")) == movements
    assert LabModule.objects.filter(key="training").exists() is not existing_group
    assert set(ChecklistRun.objects.values_list("pk", flat=True)) == run_ids
    assert set(Asset.objects.values_list("pk", flat=True)) == asset_ids
    assert set(Agreement.objects.values_list("pk", flat=True)) == agreement_ids
    assert set(Disruption.objects.values_list("pk", flat=True)) == disruption_ids
    assert set(Exercise.objects.values_list("pk", flat=True)) == exercise_ids
    assert set(Supplier.objects.values_list("pk", flat=True)) == supplier_ids
    assert set(OnboardingRun.objects.values_list("pk", flat=True)) == onboarding_ids
    assert set(DeclarationAssignment.objects.values_list("pk", flat=True)) == declaration_ids
    assert set(ChangeRecord.objects.values_list("pk", flat=True)) == change_ids
    assert set(TrainingRevision.objects.values_list("pk", flat=True)) == training_revisions


@pytest.mark.django_db
def test_seed_has_no_full_option(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    with pytest.raises(CommandError):
        call_command("seed_demo", "--full", verbosity=0)
    assert not Lab.objects.exists()


@pytest.mark.django_db
def test_fresh_seed_announces_the_demo_accounts_without_the_admin(monkeypatch):
    """The nightly-reset path: an empty database, one command, the notice is back."""
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", ADMIN_ONLY)
    monkeypatch.setenv("DEMO_RESET_NOTE", "Erased every day at 08:00 UTC.")
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    admin = User.objects.get(username="demo_admin")
    assert admin.check_password(ADMIN_ONLY) and not admin.check_password(SHARED)
    notice = Announcement.objects.get(title="Demo accounts")
    assert (notice.show_on_sign_in, notice.show_to_staff, notice.show_to_clients) == (
        True,
        False,
        False,
    )
    assert (
        "**demo_client**: client portal of a clinic, whole organization access and approval of "
        "eligible tickets raised by others"
    ) in notice.body
    assert f"Password for each: {SHARED}" in notice.body
    assert notice.body.endswith("Anyone can use these accounts. Erased every day at 08:00 UTC.")
    assert "demo_admin" not in notice.body and ADMIN_ONLY not in notice.body
    listed = set(re.findall(r"^\*\*(demo_\w+)\*\*: ", notice.body, flags=re.MULTILINE))
    # Neither the unused access-review example nor the actor that created today's
    # checklist run can sign in. Keep both out of the published account list.
    unused = User.objects.get(username=UNUSED_USERNAME)
    assert not unused.has_usable_password() and not unused.credentials_locked
    scheduled = User.objects.get(pk=system_account_id())
    assert not scheduled.is_active and not scheduled.has_usable_password()
    assert not scheduled.groups.exists() and scheduled.username not in notice.body
    assert listed == set(
        User.objects.exclude(pk__in=[admin.pk, unused.pk, scheduled.pk]).values_list(
            "username", flat=True
        )
    ) and all(User.objects.get(username=name).check_password(SHARED) for name in listed)
    assert {event.actor for event in AuditEvent.objects.filter(action="announcement.posted")} == {
        admin
    }
    # Published accounts cannot change their own credentials; the administrator's can.
    assert set(User.objects.filter(credentials_locked=True).values_list("username", flat=True)) == (
        listed
    )

    # A rerun leaves the administrator's later decision alone.
    withdraw_announcement(actor=admin, pk=notice.pk)
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    assert Announcement.objects.get(title="Demo accounts").withdrawn_at


@pytest.mark.django_db
def test_announced_demo_offers_hosting_registration_below_the_accounts(
    monkeypatch, client, settings
):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", ADMIN_ONLY)
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    hosting = Announcement.objects.get(title="Free hosting for small labs")
    url = "https://bgasoft.com/openbga/register/?product=lab-ops"
    assert hosting.body == (
        "BGASoft offers free hosting of OpenBGA Lab Ops for small labs. Check availability and "
        f"register:\n{url}"
    )
    assert (hosting.show_on_sign_in, hosting.show_to_staff, hosting.show_to_clients) == (
        True,
        True,
        False,
    )
    # Visitors need the accounts to sign in, so they come first.
    titles = ["Demo accounts", "Free hosting for small labs"]
    assert [a.title for a in announcements_for(AnonymousUser())] == titles
    page = client.get(reverse("account_login")).content.decode()
    box = page[page.index('aria-label="Announcements"') :]
    link = f'<a href="{url}">{url}</a>'
    assert box.index(titles[0]) < box.index(titles[1]) < box.index(f"register:<br>{link}")
    assert [a.title for a in announcements_for(User.objects.get(username="demo_technical"))] == [
        titles[1]
    ]
    assert not announcements_for(User.objects.get(username="demo_client")).exists()

    # Posted once: a rerun leaves the administrator's decision alone.
    withdraw_announcement(actor=User.objects.get(username="demo_admin"), pk=hosting.pk)
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    assert Announcement.objects.get(title=titles[1]).withdrawn_at

    # A demonstration whose accounts were announced earlier, without the offer, still lists
    # the accounts first.
    Announcement.objects.filter(title=titles[1]).delete()
    Announcement.objects.filter(title=titles[0]).update(
        starts_at=timezone.now().replace(second=0, microsecond=0) - timedelta(days=1)
    )
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    assert [a.title for a in announcements_for(AnonymousUser())] == titles


@pytest.mark.django_db
def test_seed_never_publishes_a_password_that_opens_the_admin_account(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("DEMO_RESET_NOTE", raising=False)
    call_command("seed_demo", verbosity=0)
    assert not Announcement.objects.exists()  # publishing is opt-in
    with pytest.raises(CommandError, match="also opens demo_admin"):
        call_command("seed_demo", announce_accounts=True, verbosity=0)
    assert not Announcement.objects.exists()

    admin = User.objects.get(username="demo_admin")
    admin.set_password(ADMIN_ONLY)
    admin.save()
    technician = User.objects.get(username="demo_technical")
    technician.set_password("changed-by-someone-else")
    technician.save()
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    body = Announcement.objects.get(title="Demo accounts").body
    assert "demo_account_manager" in body and "demo_client" in body and SHARED in body
    assert "demo_admin" not in body and "demo_technical" not in body  # only accounts it opens
    assert body.endswith("The demonstration can be reset at any time.")

    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "too-short")
    with pytest.raises(CommandError, match="DEMO_ADMIN_PASSWORD"):
        call_command("seed_demo", verbosity=0)


@pytest.mark.django_db
def test_seed_gives_the_demo_laboratory_an_identity_once(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

    lab = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
    assert lab.address_line1 == "200 Example Way" and lab.email.endswith("@example.invalid")
    assert lab_profile.logo_facts(lab)["width"] == 240
    assert [c.number for c in LabCertificate.objects.all()] == ["EX-0000000000", "EX-ACC-0000"]
    accreditation = LabCertificate.objects.get(number="EX-ACC-0000")
    assert accreditation.kind == LabCertificate.Kind.ACCREDITATION
    assert accreditation.owner.username == "demo_admin"
    assert {c.state for c in lab_profile.certificates_with_state(timezone.localdate())} == {
        "current"
    }

    # An administrator's later changes survive the next seed.
    admin = User.objects.get(username="demo_admin")
    lab_profile.remove_logo(actor=admin)
    lab_profile.remove_certificate(
        actor=admin, pk=LabCertificate.objects.first().pk, reason="Replaced in this example."
    )
    call_command("seed_demo", verbosity=0)
    lab.refresh_from_db()
    assert lab.logo_id is None and LabCertificate.objects.count() == 1


@pytest.mark.django_db
def test_seed_needs_the_length_of_a_password_used_alone(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "fourteen-chars")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    with pytest.raises(CommandError, match="DEMO_PASSWORD to at least 15 characters"):
        call_command("seed_demo", verbosity=0)
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "fourteen-chars")
    with pytest.raises(CommandError, match="DEMO_ADMIN_PASSWORD needs at least 15 characters"):
        call_command("seed_demo", verbosity=0)
    assert not User.objects.exists()
