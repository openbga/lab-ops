"""Ticket form audiences, signed definitions and the effect on existing tickets."""

from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction

from clients.models import Client, OrganizationType
from core.models import AuditEvent
from region_access.models import RegionPolicy
from request_forms import definition, services
from request_forms.models import RequestTemplate

from .test_values import current, portal_raise

pytestmark = pytest.mark.django_db


def edit(actor, template, reason="Change availability", **changes):
    return services.update_template(
        actor=actor,
        template_id=template.pk,
        expected_revision=template.revision,
        reason=reason,
        **changes,
    )


def test_create_and_copy_keep_both_audiences_and_portal_setting(admin, clinic, pickup_category):
    template = services.create_template(
        actor=admin,
        key="dropoff",
        name="Drop off",
        category=pickup_category,
        offered_in_portal=False,
        organization_types=[OrganizationType.UTILITY, "practice", "utility"],
        clients=[clinic],
    )
    copy = services.clone_template(actor=admin, template_id=template.pk, key="rush", name="Rush")
    for form in (template, copy):
        form.refresh_from_db()
        assert form.organization_types == ["practice", "utility"]
        assert list(form.clients.all()) == [clinic]
        assert not form.offered_in_portal
        event = AuditEvent.objects.get(action="request_form.created", object_id=str(form.pk))
        assert event.after["organization_types"] == form.organization_types
        assert event.after["clients"] == [clinic.pk]


def test_type_change_needs_authority_revision_and_reason(admin, agent, pickup, clinic):
    pickup.clients.add(clinic)
    with pytest.raises(PermissionDenied):
        edit(agent, pickup, organization_types=["practice"])
    with pytest.raises(ValidationError, match="reason"):
        edit(admin, pickup, reason="", organization_types=["practice"])
    updated = edit(admin, pickup, organization_types=["practice", "utility"])
    with pytest.raises(ValidationError, match="Reload"):
        edit(admin, pickup, organization_types=[])
    with pytest.raises(ValidationError, match="Nothing changed"):
        edit(admin, updated, organization_types=["utility", "practice", "practice"])

    assert updated.revision == pickup.revision + 1
    event = AuditEvent.objects.get(action="request_form.updated")
    assert event.actor == admin and event.reason == "Change availability"
    assert event.before["organization_types"] == []
    assert event.after["organization_types"] == ["practice", "utility"]
    assert event.before["clients"] == event.after["clients"] == [clinic.pk]

    renamed = edit(admin, updated, name="Courier pickup")
    assert renamed.organization_types == updated.organization_types
    named_only = edit(admin, renamed, organization_types=[])
    assert not services.offered_to(named_only, None)
    assert services.offered_to(named_only, clinic.pk)
    everyone = edit(admin, named_only, clients=[])
    assert services.offered_to(everyone, None)


def test_type_edits_preserve_named_organizations_outside_admin_scope(admin, pickup, clinic):
    pickup.clients.add(clinic)
    RegionPolicy.objects.create(is_enabled=True)
    updated = edit(admin, pickup, organization_types=["practice"])
    assert list(updated.clients.all()) == [clinic]
    with pytest.raises(ValidationError, match="clients"):
        edit(admin, updated, clients=[], organization_types=[])
    with pytest.raises(ValidationError, match="clients"):
        services.clone_template(actor=admin, template_id=pickup.pk, key="rush", name="Rush")
    assert not RequestTemplate.objects.filter(key="rush").exists()
    updated.refresh_from_db()
    assert updated.organization_types == ["practice"]
    assert list(updated.clients.all()) == [clinic]


@pytest.mark.parametrize(
    "invalid",
    [None, "", "practice", {}, 1, [None], [""], ["practice", "unknown"], [["practice"]]],
)
def test_malformed_types_never_clear_an_offer(admin, pickup, invalid):
    RequestTemplate.objects.filter(pk=pickup.pk).update(organization_types=["utility"])
    with pytest.raises(ValidationError, match="organization_types"):
        edit(admin, pickup, organization_types=invalid)
    pickup.refresh_from_db()
    assert pickup.organization_types == ["utility"]
    assert not AuditEvent.objects.filter(action="request_form.updated").exists()


def test_database_checks_type_domain_and_dimensions_and_blocks_unsafe_reversal(pickup):
    guard = import_module("request_forms.migrations.0007_organization_types").REVERSE
    with connection.cursor() as cursor:
        cursor.execute(guard)
        for array in ([""], ["unknown"], [None], [["practice"]]):
            with (
                pytest.raises(IntegrityError, match="organization_types_valid"),
                transaction.atomic(),
            ):
                cursor.execute(
                    "UPDATE request_forms_requesttemplate SET organization_types = %s::varchar[]",
                    [array],
                )
        RequestTemplate.objects.filter(pk=pickup.pk).update(organization_types=["other"])
        with pytest.raises(DatabaseError, match="0007 cannot be reversed"), transaction.atomic():
            cursor.execute(guard)


def test_type_selection_is_signed_even_without_revision_change(pickup, clinic):
    forms = RequestTemplate.objects.filter(pk=pickup.pk)
    initial = definition.read(pickup)
    forms.update(organization_types=["practice"])
    snapshot = definition.read(pickup)
    assert not snapshot.matches(initial.token)
    snapshot.template.organization_types.clear()
    assert snapshot.organization_types == ("practice",)
    forms.update(organization_types=["other"])
    assert not definition.unchanged(pickup, snapshot.token)
    Client.objects.filter(pk=clinic.pk).update(organization_type="practice")
    assert services.offered_in(snapshot, clinic)
    assert not services.offered_to(pickup, clinic)
    forms.update(organization_types=[])
    assert definition.unchanged(pickup, initial.token)


def test_reclassification_affects_new_requests_but_not_prior_answers(
    admin, agent, portal_user, pickup, clinic
):
    edit(admin, pickup, organization_types=["practice"])
    clients = Client.objects.filter(pk=clinic.pk)
    clients.update(organization_type="practice")
    assert services.offered_to(pickup, clinic)
    ticket = portal_raise(portal_user, pickup, {"count": 2})
    before = current(ticket)["count"]
    snapshot = definition.read(pickup)
    clients.update(organization_type="other")
    assert definition.unchanged(pickup, snapshot.token)
    assert not services.offered_in(snapshot, clinic.pk)
    assert not services.offered_to(pickup, clinic)
    with pytest.raises(PermissionDenied):
        portal_raise(portal_user, pickup, {"count": 3})
    services.correct_values(
        actor=agent,
        request=ticket,
        expected_definition=snapshot.token,
        values={"count": 3},
        reason="Count confirmed",
        expected={"count": before.pk},
    )
    after = current(ticket)["count"]
    assert after.replaces.value == "2" and after.value == "3"
