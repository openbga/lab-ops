"""Integration between Change control and open CAPA actions. Synthetic service desk data."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent, LabModule
from core.modules import ModuleOff
from documents.changes import origin, services
from documents.changes.models import ChangeRecord
from nonconformance import capa_services
from nonconformance.models import CapaActionState

pytestmark = pytest.mark.django_db


@pytest.fixture
def open_action(module_on, admin, lead, agent):
    LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)
    capa = capa_services.raise_capa(
        actor=admin,
        owner=agent,
        title="Missed dispatch callbacks",
        problem="The service desk missed calls logged near the end of the day.",
        origin="trend",
    )
    capa = capa_services.record_investigation(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        extent="Review the afternoon queue.",
        risk_level="",
        risk_reasoning="",
        root_cause="No one covers the callback queue at shift handover.",
        root_cause_method="",
        reason="Record what the callback review found.",
    )
    action = capa_services.add_action(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        kind="corrective",
        description="Update the callback schedule.",
        owner=agent,
        due_on=timezone.localdate(),
        done_when="The schedule names someone to cover callback handover.",
        reason="Address the handover gap.",
    )
    capa.refresh_from_db()
    capa = capa_services.plan_check(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        check_plan="Review the callback log after the new schedule starts.",
        check_from=timezone.localdate(),
        reason="Confirm the new coverage.",
    )
    capa = capa_services.submit_plan(
        actor=agent, capa=capa, expected_revision=capa.revision, note="The plan is ready."
    )
    capa_services.approve_plan(
        actor=lead, capa=capa, expected_revision=capa.revision, reason="Approve callback coverage."
    )
    return origin.origin_for(lead, capa.pk, action.pk)


def proposal(approver):
    return {
        "title": "Dispatch callback schedule",
        "description": "Assign a person to check the callback queue at shift handover.",
        "rationale": "The current schedule does not cover shift handover.",
        "impact": "The afternoon supervisor will assign callback coverage.",
        "approver": approver,
        "effective_on": timezone.localdate(),
    }


def launch_url(action):
    return reverse("documents:changes:from-action", args=(action.capa_id, action.pk))


def capa_url(action):
    return reverse("nonconformance:capa-detail", args=(action.capa_id,))


def finish_action(action, actor):
    return capa_services.finish_action(
        actor=actor,
        capa=action.capa,
        action=action,
        expected_revision=action.capa.revision,
        note="The dispatch callback schedule now covers the handover.",
    )


def test_launch_links_both_records_and_keeps_capa_work_separate(
    client, open_action, admin, lead, agent
):
    action = open_action
    client.force_login(admin)
    assert launch_url(action) in client.get(capa_url(action)).content.decode()
    page = client.get(launch_url(action))
    assert page.status_code == 200
    revision = page.context["form"]["origin_revision"].value()
    assert revision == action.capa.revision
    capa_events = AuditEvent.objects.filter(object_type__startswith="nonconformance.").count()

    submitted = {**proposal(lead.pk), "origin_revision": revision}
    response = client.post(launch_url(action), submitted)
    record = ChangeRecord.objects.get(origin=action)
    change_url = reverse("documents:changes:detail", args=(record.pk,))
    assert response.status_code == 302
    assert response.url == change_url
    assert (
        AuditEvent.objects.filter(object_type__startswith="nonconformance.").count() == capa_events
    )
    action.refresh_from_db()
    assert action.state == CapaActionState.OPEN
    assert action.capa.revision == revision

    finish_action(action, agent)
    capa_page = client.get(capa_url(action)).content.decode()
    assert change_url in capa_page
    assert launch_url(action) not in capa_page
    detail = client.get(change_url)
    assert detail.status_code == 200
    assert capa_url(action) in detail.content.decode()

    stale = client.post(launch_url(action), submitted)
    assert stale.status_code == 200
    assert stale.context["form"]["title"].value() == submitted["title"]
    assert origin.NOT_OPEN in stale.content.decode()
    assert ChangeRecord.objects.filter(origin=action).count() == 1

    client.force_login(agent)  # CAPA owner and action assignee, without a change-control role.
    capa_page = client.get(capa_url(action)).content.decode()
    assert record.number not in capa_page
    assert change_url not in capa_page
    assert client.get(launch_url(action)).status_code == 403
    with pytest.raises(PermissionDenied):
        services.create(actor=agent, origin=action, origin_revision=revision, **proposal(lead))


def test_origin_save_rechecks_capa_revision_and_action_state(open_action, lead, agent):
    action = open_action
    revision = action.capa.revision
    finish_action(action, agent)

    with pytest.raises(ValidationError, match="CAPA changed after you opened it"):
        services.create(actor=lead, origin=action, origin_revision=revision, **proposal(lead))
    action.refresh_from_db()
    with pytest.raises(ValidationError, match="Only an open action"):
        services.create(
            actor=lead, origin=action, origin_revision=action.capa.revision, **proposal(lead)
        )
    assert not ChangeRecord.objects.exists()


def test_action_must_belong_to_named_capa(client, open_action, lead):
    other = capa_services.raise_capa(
        actor=lead,
        title="Missing dispatch checklist",
        problem="The evening shift cannot find the handover checklist.",
        origin="trend",
    )
    client.force_login(lead)
    url = reverse("documents:changes:from-action", args=(other.pk, open_action.pk))
    assert client.get(url).status_code == 404
    with pytest.raises(Http404):
        origin.origin_for(lead, other.pk, open_action.pk)


def test_cross_links_require_both_modules(client, open_action, lead):
    action = open_action
    revision = action.capa.revision
    record = services.create(actor=lead, origin=action, origin_revision=revision, **proposal(lead))
    change_url = reverse("documents:changes:detail", args=(record.pk,))
    client.force_login(lead)

    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    detail = client.get(change_url)
    assert detail.status_code == 200
    assert capa_url(action) not in detail.content.decode()
    assert client.get(launch_url(action)).status_code == 404
    with pytest.raises(ModuleOff):
        services.create(actor=lead, origin=action, origin_revision=revision, **proposal(lead))

    LabModule.objects.filter(key="nonconformance").update(is_enabled=True)
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    capa_page = client.get(capa_url(action)).content.decode()
    assert change_url not in capa_page
    assert launch_url(action) not in capa_page
    assert record.number not in capa_page


@pytest.mark.parametrize("disabled", ["documents", "nonconformance"])
def test_launch_address_is_absent_before_redirects_and_csrf(open_action, disabled):
    LabModule.objects.filter(key=disabled).update(is_enabled=False)
    browser = Client(enforce_csrf_checks=True)
    url = launch_url(open_action)
    assert browser.get(url.rstrip("/")).status_code == 404
    assert browser.post(url).status_code == 404
