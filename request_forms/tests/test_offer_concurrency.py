"""A form and its organization's type can both change during ticket intake."""

import pytest
from django.db import OperationalError, transaction
from django.urls import reverse
from django.utils.html import escape

from clients.models import OrganizationType
from clients.services import update_client
from core.models import AuditEvent
from desk import services as desk_services
from desk.models import RequestEntry, ServiceRequest
from request_forms import definition, portal_views, services
from request_forms.models import FieldValue, FilledForm

from .conftest import revision_of
from .test_capture_consistency import MARK, Inputs, guidance, log_request, login, other_connection
from .test_values import portal_raise

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def practice_form(pickup, clinic):
    clinic.organization_type = OrganizationType.PRACTICE
    clinic.save(update_fields=["organization_type"])
    pickup.organization_types = [OrganizationType.PRACTICE]
    pickup.save(update_fields=["organization_types"])
    return pickup


def reclassify_before_lock(admin, clinic, monkeypatch):
    create = desk_services.create_request

    def create_after_edit(**kwargs):
        # The form is already locked and the account or picker still holds the old type.
        other_connection(
            lambda: update_client(
                actor=admin,
                client_id=clinic.pk,
                expected_revision=clinic.revision,
                organization_type=OrganizationType.HEALTHCARE,
                reason="Correct the organization type",
            )
        )
        return create(**kwargs)

    monkeypatch.setattr(desk_services, "create_request", create_after_edit)


@pytest.mark.parametrize("path", ["portal", "staff"])
@pytest.mark.parametrize("change", ["form", "organization"])
def test_offer_withdrawn_during_save(
    path, change, client, agent, admin, clinic, portal_user, practice_form, monkeypatch
):
    """A concurrent edit commits after validation, just before intake locks the edited row."""
    template = practice_form
    login(client, agent if path == "staff" else portal_user)
    url = reverse("portal_forms:raise", args=[template.key])
    page = (
        guidance(client, template.category, clinic, template)
        if path == "staff"
        else client.get(url)
    )
    token = Inputs(page).values["form_definition"]

    if change == "form":
        read = definition.read

        def read_after_edit(*args, **kwargs):
            if kwargs.get("for_write"):
                other_connection(
                    lambda: services.update_template(
                        actor=admin,
                        template_id=template.pk,
                        expected_revision=revision_of(template),
                        organization_types=[OrganizationType.UTILITY],
                        reason="Limit pickups to utilities",
                    )
                )
            return read(*args, **kwargs)

        monkeypatch.setattr(definition, "read", read_after_edit)
    else:
        reclassify_before_lock(admin, clinic, monkeypatch)

    if path == "staff":
        response = log_request(
            client,
            template.category,
            clinic,
            page,
            template,
            **{"field-count": "3", "field-courier": MARK},
        )
        assert response.status_code == 200
        body = response.content.decode()
        assert body.count(escape(services.NOT_OFFERED)) == 1
        assert 'value="Sample pickup"' in body
    else:
        response = client.post(
            url, {"form_definition": token, "field-count": "3", "field-patient": MARK}
        )
        assert response.status_code == 302 and response.url == reverse("portal_forms:choose")
        body = client.get(response.url).content.decode()
        assert portal_views.NO_LONGER_OFFERED in body
        assert template.portal_label not in body

    assert MARK not in body and token not in body and 'name="field-count"' not in body
    assert not ServiceRequest.objects.exists()
    assert not RequestEntry.objects.exists()
    assert not FilledForm.objects.exists()
    assert not FieldValue.objects.exists()
    assert not AuditEvent.objects.filter(
        action__in=["request.created", "entry.added", "request_form.filled"]
    ).exists()
    assert AuditEvent.objects.filter(
        action="request_form.updated" if change == "form" else "client.updated", actor=admin
    ).exists()


def test_named_organization_can_still_submit_when_its_type_changes_during_save(
    admin, clinic, practice_form, portal_user, monkeypatch
):
    practice_form.clients.add(clinic)
    reclassify_before_lock(admin, clinic, monkeypatch)
    ticket = portal_raise(portal_user, practice_form, {"count": 3})
    clinic.refresh_from_db()
    assert clinic.organization_type == OrganizationType.HEALTHCARE
    assert ticket.client_id == clinic.pk
    assert FieldValue.objects.get(filled_form__request=ticket, key="count").value == "3"


def test_offer_rows_remain_locked_until_ticket_commits(practice_form, clinic, portal_user):
    def try_edit(row):
        return other_connection(
            lambda: type(row).objects.select_for_update(no_key=True, nowait=True).get(pk=row.pk)
        )

    with transaction.atomic():
        portal_raise(portal_user, practice_form, {"count": 3})
        for row in (practice_form, clinic):
            with pytest.raises(OperationalError) as blocked:
                try_edit(row)
            assert blocked.value.__cause__.sqlstate == "55P03"

    for row in (practice_form, clinic):
        assert try_edit(row) == row
