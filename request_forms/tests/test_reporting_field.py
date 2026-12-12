"""Setup and intake agree on the one number a ticket can contribute to approval totals."""

from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core.models import AuditEvent
from request_forms import definition, services
from request_forms.forms import TemplateEditForm
from request_forms.models import Audience, FieldKind, FilledForm, RequestTemplate

from .test_client_instructions import edit_data
from .test_values import portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def choose(actor, template, field):
    return services.update_template(
        actor=actor,
        template_id=template.pk,
        expected_revision=template.revision,
        reporting_field=field,
        reason="Change the number to total.",
    )


def test_setup_audits_the_choice_and_an_explicit_clear(client, admin, agent, pickup):
    number = pickup.fields.get(key="count")
    with pytest.raises(PermissionDenied):
        choose(agent, pickup, number)
    client.force_login(admin)
    url = reverse("request_forms:template-edit", args=[pickup.pk])
    token = definition.token(pickup)
    assert client.post(url, edit_data(pickup, reporting_field=number.pk)).status_code == 302
    assert not definition.unchanged(pickup, token)
    with pytest.raises(ValidationError, match=services.STALE):
        choose(admin, pickup, None)
    event = AuditEvent.objects.get(action="request_form.updated")
    assert event.actor == admin and event.reason
    assert (event.before["reporting_field"], event.after["reporting_field"]) == (None, number.pk)
    pickup.refresh_from_db()
    assert client.post(url, edit_data(pickup, description="Delivery service")).status_code == 302
    pickup.refresh_from_db()
    assert pickup.reporting_field == number
    copy = services.clone_template(actor=admin, template_id=pickup.pk, key="copy", name="Copy")
    assert copy.reporting_field is None
    assert client.post(url, edit_data(pickup, reporting_field="")).status_code == 302
    pickup.refresh_from_db()
    assert pickup.reporting_field is None


def test_setup_rechecks_field_membership_type_and_protection(admin, pickup, staff_template):
    other = staff_template.fields.create(key="cost", label="Cost", kind=FieldKind.NUMBER)
    inactive = pickup.fields.create(key="old", label="Old", kind=FieldKind.NUMBER, is_active=False)
    patient = pickup.fields.create(
        key="code", label="Code", kind=FieldKind.NUMBER, holds_patient_information=True
    )
    form = TemplateEditForm(instance=pickup)
    assert list(form.fields["reporting_field"].queryset) == [pickup.fields.get(key="count")]
    for invalid in (other, inactive, patient, pickup.fields.get(key="courier")):
        posted = TemplateEditForm(edit_data(pickup, reporting_field=invalid.pk), instance=pickup)
        assert "reporting_field" in posted.errors
        with pytest.raises(ValidationError) as caught:
            choose(admin, pickup, invalid)
        assert "reporting_field" in caught.value.message_dict
    assert not AuditEvent.objects.filter(action="request_form.updated").exists()


def test_privacy_form_has_no_reporting_choice(admin, staff_template):
    category = staff_template.category
    category.preset = "privacy"
    category.is_restricted = True
    category.save()
    number = staff_template.fields.create(key="count", label="Count", kind=FieldKind.NUMBER)
    assert "reporting_field" not in TemplateEditForm(instance=staff_template).fields
    with pytest.raises(ValidationError, match="reporting_field"):
        choose(admin, staff_template, number)


def test_incompatible_change_requires_explicit_removal(admin, pickup):
    number = pickup.fields.get(key="count")
    configured = choose(admin, pickup, number)
    for change in (
        {"kind": FieldKind.SHORT_TEXT},
        {"is_active": False},
        {"holds_patient_information": True},
    ):
        with pytest.raises(ValidationError, match="No totals"):
            services.update_field(
                actor=admin,
                field_id=number.pk,
                expected_revision=number.revision,
                reason="Reclassify.",
                **change,
            )
    choose(admin, configured, None)
    services.update_field(
        actor=admin,
        field_id=number.pk,
        expected_revision=number.revision,
        reason="Reclassify.",
        holds_patient_information=True,
    )
    # A previously loaded choice must be checked against the current field.
    pickup.refresh_from_db()
    with pytest.raises(ValidationError, match="reporting_field"):
        choose(admin, pickup, number)


def test_capture_pins_even_unanswered_fields_without_backfilling(admin, agent, portal_user, pickup):
    previous = portal_raise(portal_user, pickup, {"count": 2})
    number = pickup.fields.create(
        key="cost", label="Estimated cost", kind=FieldKind.NUMBER, audience=Audience.STAFF
    )
    configured = choose(admin, pickup, number)
    ticket = portal_raise(portal_user, pickup, {"count": 3})
    audit = AuditEvent.objects.get(
        action="request_form.filled", object_id=str(ticket.filled_form.pk)
    )
    assert audit.after["reporting_field"] == "cost"
    token = definition.token(pickup)
    RequestTemplate.objects.filter(pk=pickup.pk).update(
        reporting_field=pickup.fields.get(key="count")
    )
    assert not definition.unchanged(pickup, token)
    choose(admin, configured, None)
    latest = staff_raise(agent, pickup, {"count": 4})
    assert list(
        FilledForm.objects.order_by("pk").values_list("request_id", "reporting_field_id")
    ) == [(previous.pk, None), (ticket.pk, number.pk), (latest.pk, None)]


def test_rollback_guard_protects_both_setup_and_historical_links(admin, portal_user, pickup):
    guard = import_module("request_forms.migrations.0006_approval_reporting_field").REVERSE
    with connection.cursor() as cursor:
        cursor.execute(guard)
        configured = choose(admin, pickup, pickup.fields.get(key="count"))
        with pytest.raises(DatabaseError, match="0006 cannot be reversed"), transaction.atomic():
            cursor.execute(guard)
        portal_raise(portal_user, configured, {"count": 2})
        choose(admin, configured, None)
        with pytest.raises(DatabaseError, match="0006 cannot be reversed"), transaction.atomic():
            cursor.execute(guard)
