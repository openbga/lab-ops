"""A team join uses the reader's account as it stands when the service records the membership."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.urls import reverse

from documents import services
from documents.models import ReadingRequest
from teams import services as team_services
from teams.models import TeamMembership

from .test_concurrency import in_thread
from .test_reading_requests import assign, release
from .test_reviews import fresh, new_document


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["deactivate", "remove-role"])
def test_team_join_rechecks_account_before_making_reading_request(
    client, lead, director, team, pdf, tech, module_on, monkeypatch, change
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    assign(lead, document, team=team)
    client.force_login(lead)

    # The form has accepted the selection. Let a second transaction change that account
    # before the real membership service starts. Both writes use their normal code paths.
    selected = threading.Event()
    changed = threading.Event()
    add_member = team_services.add_member

    def after_form_validation(**kwargs):
        selected.set()
        assert changed.wait(15), "account update did not finish"
        return add_member(**kwargs)

    monkeypatch.setattr(team_services, "add_member", after_form_validation)
    url = reverse("teams:team-detail", args=[team.pk])
    with ThreadPoolExecutor(1) as pool:
        submitted = pool.submit(in_thread(lambda: client.post(url, {"user": tech.pk})))
        try:
            assert selected.wait(15), "team form did not accept the initial selection"
            current = fresh(tech)
            if change == "deactivate":
                current.is_active = False
                current.save(update_fields=["is_active"])
            else:
                current.groups.clear()
        finally:
            changed.set()
        response = submitted.result(timeout=20)

    assert (
        TeamMembership.objects.filter(team=team, user=tech).count(),
        ReadingRequest.objects.filter(person=tech, version=version).count(),
    ) == (0, 0)
    assert response.status_code == 200
    assert response.context["member_form"].has_error("user")
