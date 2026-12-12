"""The software register and risk scale, using only synthetic systems and staff."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.http import Http404
from django.urls import reverse

from accounts.models import User
from clients.models import Client
from core.lists import list_rows
from core.models import AuditEvent, LabModule
from labeval import register
from labeval.common import read_version
from labeval.models import RiskLevel, SoftwareSystem, SoftwareVersion
from labeval.register_views import system_query

pytestmark = pytest.mark.django_db


def person(name, role):
    account = User.objects.create_user(name, f"{name}@example.invalid")
    account.groups.add(Group.objects.get_or_create(name=role)[0])
    return account


@pytest.fixture
def enabled():
    return LabModule.objects.create(key="labeval", is_enabled=True)


@pytest.fixture
def supervisor(enabled):
    return person("lead", "supervisor")


@pytest.fixture
def owner():
    return person("owner", "technical")


@pytest.fixture
def level(supervisor):
    return register.add_risk_level(
        actor=supervisor, name="Review", rank=10, description="A second person checks the output."
    )


@pytest.fixture
def details(level):
    return {
        "label": "1.0",
        "supplier": "Example office",
        "intended_use": "Print parcel labels",
        "configuration": "Use local printer",
        "connections": "Courier service",
        "risk_level": level,
        "risk_reason": "Staff verify the address.",
    }


@pytest.fixture
def system(supervisor, owner, details):
    return register.register_system(actor=supervisor, name="Label writer", owner=owner, **details)


def test_registration_is_atomic_and_has_no_implicit_approval(supervisor, owner, details):
    assert not SoftwareSystem.objects.exists()
    with pytest.raises(ValidationError):
        register.register_system(
            actor=supervisor, name="Unfinished", owner=owner, **{**details, "risk_reason": "   "}
        )
    assert not SoftwareSystem.objects.exists()
    system = register.register_system(
        actor=supervisor, name=" Label   writer ", owner=owner, **details
    )
    assert system.name == "Label writer"
    assert system.approved is None
    first = system.versions.get()
    assert first == system.candidate
    event = AuditEvent.objects.get(action="labeval.registered")
    assert event.actor == supervisor
    assert event.after["intended_use"] == first.intended_use
    assert event.after["risk_level"] == first.risk_level.name
    assert first.created_by == supervisor
    with pytest.raises(ValidationError, match="already"):
        register.register_system(actor=supervisor, name="LABEL WRITER", owner=owner, **details)
    assert SoftwareSystem.objects.count() == 1


def test_risk_scale_has_no_defaults_and_preserves_meaning(
    supervisor, owner, system, level, details
):
    assert RiskLevel.objects.count() == 1
    with pytest.raises(PermissionDenied):
        register.add_risk_level(actor=owner, name="Different", rank=20)
    with pytest.raises(ValidationError, match="rank"):
        register.add_risk_level(actor=supervisor, name="Different", rank=10)
    with pytest.raises(ValidationError):
        register.retire_risk_level(actor=supervisor, pk=level.pk, reason="")
    register.retire_risk_level(actor=supervisor, pk=level.pk, reason="New procedure")
    assert system.candidate.risk_level.name == "Review"
    with pytest.raises(ValidationError):
        register.register_system(actor=supervisor, name="Other system", owner=owner, **details)
    register.add_risk_level(actor=supervisor, name="New definition", rank=10)
    with pytest.raises(ValidationError):
        register.add_risk_level(actor=supervisor, name="review", rank=20)
    with pytest.raises(DatabaseError), transaction.atomic():
        RiskLevel.objects.filter(pk=level.pk).update(is_active=True)


def test_authorization_and_module_checked_on_every_step(
    client, enabled, supervisor, owner, system, details
):
    other = person("reader", "account_manager")
    record = reverse("labeval:system-detail", args=[system.pk])
    new = reverse("labeval:system-create")
    client.force_login(other)
    assert client.get(record).status_code == 200
    assert client.get(new).status_code == client.post(new).status_code == 403
    assert client.get(reverse("labeval:version-add", args=[system.pk])).status_code == 403
    with pytest.raises(PermissionDenied):
        register.change_owner(
            actor=owner, pk=system.pk, revision=system.revision, owner=other, reason="Move"
        )
    client_org = Client.objects.create(account_number="AC-1", name="Sample agency")
    for user in [
        User.objects.create_user("external", client=client_org),
        User.objects.create_user("unassigned", "unassigned@example.invalid"),
    ]:
        client.force_login(user)
        assert client.get(record).status_code == 403
        with pytest.raises(PermissionDenied):
            system_query(user)
        with pytest.raises(ValidationError):
            register.register_system(actor=supervisor, name="Invalid owner", owner=user, **details)
    client.force_login(supervisor)
    enabled.is_enabled = False
    enabled.save(update_fields=["is_enabled"])
    for url in [new, record, reverse("labeval:system-list"), reverse("labeval:risk-list")]:
        assert client.get(url).status_code == client.post(url).status_code == 404
    with pytest.raises(Http404):
        register.register_system(actor=supervisor, name="Off", owner=owner, **details)
    with pytest.raises(Http404):
        read_version(supervisor, system.pk, system.candidate.pk)
    assert SoftwareSystem.objects.filter(pk=system.pk).exists()


def test_candidate_and_previous_use_survive_corrections(owner, system, details):
    original = system.candidate
    kwargs = {"actor": owner, "pk": system.pk, "revision": system.revision}
    with pytest.raises(ValidationError, match="already"):
        register.add_version(**kwargs, changes="Wrong version", **details)
    with pytest.raises(Http404):
        register.withdraw_version(**kwargs, version_pk=original.pk + 1, reason="Misread")
    with pytest.raises(ValidationError):
        register.withdraw_version(**kwargs, version_pk=original.pk, reason="")
    register.withdraw_version(**kwargs, version_pk=original.pk, reason="Wrong configuration")
    with pytest.raises(ValidationError, match="changed"):
        register.add_version(**kwargs, changes="Correct printer", **details)
    system.refresh_from_db()
    new = register.add_version(
        actor=owner,
        pk=system.pk,
        revision=system.revision,
        changes="Correct printer",
        **{**details, "configuration": "Shared printer"},
    )
    assert new == system.candidate
    assert new.previous_id is None
    original.refresh_from_db()
    assert original.status == SoftwareVersion.Status.RETIRED
    assert original.configuration == details["configuration"]
    assert original.retired_on and not original.approved_on
    assert (
        AuditEvent.objects.get(action="labeval.version_withdrawn").reason == "Wrong configuration"
    )
    for version in (original, new):
        with pytest.raises(DatabaseError), transaction.atomic():
            SoftwareVersion.objects.filter(pk=version.pk).update(intended_use="Replacement")
        with pytest.raises(DatabaseError), transaction.atomic():
            version.delete()


def test_revision_and_role_change_during_owner_assignment(client, supervisor, owner, system):
    client.force_login(supervisor)
    url = reverse("labeval:system-owner", args=[system.pk])
    new_owner = person("new", "client_services")
    data = {"owner": new_owner.pk, "revision": system.revision, "reason": "New team"}
    register.change_owner(
        actor=supervisor,
        pk=system.pk,
        revision=system.revision,
        owner=supervisor,
        reason="Interim owner",
    )
    response = client.post(url, data)
    assert response.status_code == 200
    assert "This system changed" in response.content.decode()
    assert "New team" in response.content.decode()
    system.refresh_from_db()
    assert system.owner == supervisor
    assert str(response.context["form"]["revision"].value()) == str(system.revision)
    new_owner.groups.clear()
    with pytest.raises(ValidationError, match="active"):
        register.change_owner(
            actor=supervisor,
            pk=system.pk,
            revision=system.revision,
            owner=new_owner,
            reason="Delayed handover",
        )
    supervisor.groups.clear()
    with pytest.raises(PermissionDenied):
        register.change_owner(
            actor=supervisor, pk=system.pk, revision=system.revision, owner=owner, reason="No role"
        )


def test_register_pages_filters_and_dashboard_scope(client, supervisor, owner, details, system):
    client.force_login(supervisor)
    first = system.candidate
    for name, args in [
        ("risk-list", []),
        ("risk-retire", [first.risk_level_id]),
        ("risk-add", []),
        ("system-create", []),
        ("system-detail", [system.pk]),
        ("system-owner", [system.pk]),
        ("version-withdraw", [system.pk, first.pk]),
    ]:
        response = client.get(reverse("labeval:" + name, args=args))
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
    url = reverse("labeval:system-list")
    for params, count in [
        ({"status": "validating", "q": "PARCEL"}, 1),
        ({"q": "office"}, 1),
        ({"status": "approved"}, 0),
        ({"mine": "yes"}, 0),
        ({"risk_level": first.risk_level_id}, 1),
        ({"status": "invalid"}, 0),
    ]:
        assert list_rows(params, **system_query(supervisor)).count() == count
        page = client.get(url, params)
        assert page.status_code == 200
        assert len(page.context["page_obj"]) == count
    assert list_rows({"mine": "yes"}, **system_query(owner)).get() == system
    assert client.get(url, {"sort": "owner"}).context["page_obj"][0] == system
    post = {
        **details,
        "name": "Second system",
        "owner": owner.pk,
        "risk_level": first.risk_level_id,
        "status": "approved",
    }
    response = client.post(reverse("labeval:system-create"), post)
    second = SoftwareSystem.objects.get(name="Second system")
    assert response.url == reverse("labeval:system-detail", args=[second.pk])
    assert second.candidate and not second.approved


@pytest.mark.django_db(transaction=True)
def test_two_owner_changes_from_the_same_revision_have_one_winner(supervisor, system):
    contenders = [person("one", "technical"), person("two", "technical")]
    ready = Barrier(2)

    def transfer(owner):
        try:
            ready.wait(timeout=10)
            register.change_owner(
                actor=supervisor,
                pk=system.pk,
                revision=system.revision,
                owner=owner,
                reason="Handover",
            )
            return owner
        except ValidationError as exc:
            assert "changed" in str(exc)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(transfer, contenders))
    system.refresh_from_db()
    assert results.count(None) == 1 and system.owner in results
    assert AuditEvent.objects.filter(action="labeval.owner_changed").count() == 1


def test_version_must_start_against_this_systems_own_approval(supervisor, owner, details, system):
    other = register.register_system(actor=supervisor, name="Other", owner=owner, **details)
    original = system.candidate
    register.withdraw_version(
        actor=owner,
        pk=system.pk,
        revision=system.revision,
        version_pk=original.pk,
        reason="Different build",
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        SoftwareVersion.objects.create(
            system=system,
            created_by=owner,
            previous=other.candidate,
            changes="Different build",
            **details,
        )
    assert system.candidate is None


def test_refused_risk_assignment_and_stale_form_keep_work(client, supervisor, owner, system):
    client.force_login(supervisor)
    candidate = system.candidate
    url = reverse("labeval:version-withdraw", args=[system.pk, candidate.pk])
    register.change_owner(
        actor=supervisor,
        pk=system.pk,
        revision=system.revision,
        owner=supervisor,
        reason="Staff transfer",
    )
    stale = client.post(url, {"revision": system.revision, "reason": "   "})
    assert "This system changed" in stale.content.decode()
    assert stale.context["form"]["reason"].errors
    system.refresh_from_db()
    register.withdraw_version(
        actor=supervisor,
        pk=system.pk,
        revision=system.revision,
        version_pk=candidate.pk,
        reason="Stale configuration",
    )
    assert "Cannot save" in client.get(url).content.decode()
    add = reverse("labeval:version-add", args=[system.pk])
    system.refresh_from_db()
    fields = {
        "label": "1.1",
        "revision": system.revision,
        "risk_level": candidate.risk_level_id,
        "changes": "Updated layout",
        "supplier": candidate.supplier,
        "intended_use": candidate.intended_use,
        "configuration": "New layout",
        "risk_reason": candidate.risk_reason,
    }
    register.retire_risk_level(actor=supervisor, pk=candidate.risk_level_id, reason="Replaced")
    response = client.post(add, fields)
    assert response.context["form"]["risk_level"].errors
    assert "Updated layout" in response.content.decode()
    assert system.candidate is None


def test_failed_audit_rolls_back_the_change(monkeypatch, supervisor, system):
    def fail(**kwargs):
        raise RuntimeError("Audit store unavailable")

    monkeypatch.setattr("labeval.common.record_event", fail)
    old_owner = system.owner
    with pytest.raises(RuntimeError, match="Audit store"):
        register.change_owner(
            actor=supervisor,
            pk=system.pk,
            revision=system.revision,
            owner=supervisor,
            reason="Handover",
        )
    system.refresh_from_db()
    assert system.owner == old_owner
    assert system.revision == 1


@pytest.mark.parametrize(
    "role", ["admin", "supervisor", "technical", "client_services", "account_manager"]
)
def test_staff_authority_on_list_and_record(role, system, client):
    reader = person(f"{role}_reader", role)
    client.force_login(reader)
    listing = client.get(reverse("labeval:system-list"))
    assert system.name in listing.content.decode()
    assert reverse("labeval:review-list") in listing.content.decode()
    manages = role in {"admin", "supervisor"}
    create_link = f'href="{reverse("labeval:system-create")}"'
    assert (create_link in listing.content.decode()) is manages
    record = client.get(reverse("labeval:system-detail", args=[system.pk]))
    assert record.status_code == 200
    assert reverse("labeval:history", args=[system.pk]) in record.content.decode()
    assert record.context["can_manage"] is manages
    assert record.context["can_work"] is manages
    assert (
        reverse("labeval:plan-list", args=[system.pk, system.candidate.pk])
        in record.content.decode()
    )
    assert (
        reverse("labeval:release-detail", args=[system.pk, system.candidate.pk])
        in record.content.decode()
    )
