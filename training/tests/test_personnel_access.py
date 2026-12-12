"""Remote options are scoped to a single staff record at the time of the request."""

import pytest
from django.urls import reverse

from core.models import LabModule
from training.personnel.services import set_supervisor

pytestmark = pytest.mark.usefixtures("module_on")


def choices(client, user, lookup, **query):
    client.force_login(user)
    return client.get(reverse("lookup", args=[f"personnel-{lookup}"]), query)


def test_supervisor_options_only_for_administrator_and_one_subject(
    client, admin, lead, tech, portal, make_user
):
    former = make_user("former", "supervisor", is_active=False)
    for user in (lead, tech, portal):
        assert choices(client, user, "supervisors", person=tech.pk).status_code == 403
    for invalid in ({}, {"person": ""}, {"person": [tech.pk, lead.pk]}, {"person": "bad"}):
        assert choices(client, admin, "supervisors", **invalid).status_code == 403
    assert choices(client, admin, "supervisors", person=former.pk).status_code == 404
    rows = choices(client, admin, "supervisors", person=admin.pk).json()["results"]
    assert [item["value"] for item in rows] == [str(lead.pk)]


def test_position_choices_follow_assignment_and_both_module_switches(
    client, admin, tech, lead, version, module_on
):
    def get(user):
        return choices(client, user, "positions", person=tech.pk, q="DOC 101")

    assert get(lead).status_code == get(tech).status_code == 403
    set_supervisor(
        actor=admin, person=tech, expected_revision=0, supervisor=lead, reason="First assignment."
    )
    options = get(lead).json()["results"]
    assert options == get(admin).json()["results"]
    assert [item["value"] for item in options] == [str(version.pk)]
    assert "DOC-101" in options[0]["text"]
    set_supervisor(
        actor=admin, person=tech, expected_revision=1, supervisor=None, reason="Rotation ended."
    )
    assert get(lead).status_code == 403
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert get(admin).json() == {"results": [], "more": False}
    module_on.is_enabled = False
    module_on.save()
    assert get(admin).status_code == 404


def test_position_only_file_has_no_history_link_or_export_when_documents_are_off(
    client, admin, tech, version
):
    from training.personnel.services import set_position

    entry = set_position(
        actor=admin, person=tech, version=version, expected_revision=0, reason="Initial role."
    )
    person_page = reverse("training:person", args=[tech.pk])
    history = reverse("record_history:detail", args=["personnel_file", entry.pk])
    client.force_login(tech)
    assert history in client.get(person_page).text
    assert client.get(history).status_code == 200
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    page = client.get(person_page)
    assert page.status_code == 200
    assert history not in page.text and "DOC-101" not in page.text
    assert client.get(history).status_code == 404
    for route in ("csv", "print"):
        url = reverse("record_history:" + route, args=["personnel_file", entry.pk])
        assert client.post(url).status_code == 404


def test_assigned_automation_account_never_gains_personnel_access(admin, tech, lead):
    from django.core.exceptions import PermissionDenied, ValidationError

    from jobs.models import JobSettings
    from training.personnel import selectors, services

    services.set_supervisor(
        actor=admin, person=tech, supervisor=lead, expected_revision=0, reason="First assignment."
    )
    JobSettings.objects.create(system_account=admin, rule_account=lead)
    for actor in (lead, admin):
        assert not selectors.can_view(actor, tech)
        assert not selectors.supervisors().filter(pk=actor.pk).exists()
        assert not selectors.active_staff().filter(pk=actor.pk).exists()
        with pytest.raises(PermissionDenied):
            services.hold_reader(actor=actor, person_id=tech.pk)
    JobSettings.objects.update(system_account=None, rule_account=tech)
    with pytest.raises(ValidationError):
        services.set_supervisor(
            actor=admin, person=tech, supervisor=admin, expected_revision=1, reason="New role."
        )
