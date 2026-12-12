"""Read access, form eligibility, lookup scopes and stale forms for service risks."""

import pytest
from django.urls import reverse

from nonconformance import risks
from nonconformance.models import Capa, CapaOrigin, ServiceRisk
from nonconformance.tests.test_service_risks import FRIDAY, REASON, TRIAL, retire, trial
from nonconformance.tests.test_service_risks import capa as capa
from nonconformance.tests.test_service_risks import details as details
from nonconformance.tests.test_service_risks import risk as risk

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def url(action, risk=None):
    return reverse(f"nonconformance:risk-{action}", args=[risk.pk] if risk else [])


def test_staff_read_and_action_permissions(client, agent, tech, lead, risk):
    client.force_login(agent)
    register = client.get(url("list"))
    assert risk.description in register.text
    assert url("create") not in register.text
    detail = client.get(url("detail", risk))
    assert risk.action in detail.text and "no-store" in detail["Cache-Control"]
    assert url("review", risk) not in detail.text
    history = reverse("record_history:detail", args=[risks.FAMILY, risk.pk])
    assert history in detail.text
    assert risk.description in client.get(history).text
    for path in (url("create"), url("review", risk)):
        assert client.get(path).status_code == 403
        assert client.post(path).status_code == 403
    client.force_login(tech)
    assert url("review", risk) in client.get(url("detail", risk)).text
    assert client.get(url("create")).status_code == 403
    client.force_login(lead)
    assert url("create") in client.get(url("list")).text
    assert client.get(url("review", risk)).status_code == 200


def test_register_hidden_while_off_and_for_nonstaff(client, risk, portal, no_role, lead, module_on):
    paths = (
        url("list"),
        url("create"),
        url("detail", risk),
        url("review", risk),
        reverse("record_history:detail", args=[risks.FAMILY, risk.pk]),
        reverse("lookup", args=["risk-owners"]),
        reverse("lookup", args=["risk-capas"]),
        reverse("lookup", args=["risk-capas"], query={"risk": risk.pk}),
    )
    for user in (portal, no_role):
        client.force_login(user)
        for path in paths:
            response = client.get(path)
            assert response.status_code == 403, path
            assert risk.description not in response.text
    client.force_login(lead)
    module_on.is_enabled = False
    module_on.save()
    for path in paths:
        assert client.get(path).status_code == 404, path
    for path in (url("create"), url("review", risk)):
        assert client.post(path).status_code == 404
    assert url("list") not in client.get(reverse("dashboard")).text


@pytest.mark.parametrize("route", ["print", "csv"])
def test_retired_risk_exports_require_enabled_module(
    client, route, risk, tech, lead, agent, module_on
):
    retire(trial(risk, tech), lead)
    client.force_login(agent)
    path = reverse(f"record_history:{route}", args=[risks.FAMILY, risk.pk])
    response = client.post(path)
    assert response.status_code == 200
    report = b"".join(response.streaming_content)
    assert TRIAL.encode() in report and REASON.encode() in report

    module_on.is_enabled = False
    module_on.save()
    assert client.post(path).status_code == 404


def test_risk_picker_scopes_search_paging_and_retirement(
    client, make_user, lead, agent, tech, risk, capa
):
    owners = reverse("lookup", args=["risk-owners"])
    capas = reverse("lookup", args=["risk-capas"])
    for actor in (agent, tech):
        client.force_login(actor)
        assert client.get(owners).status_code == 403
        assert client.get(capas).status_code == 403
    client.force_login(lead)
    for number in range(21):
        make_user(f"route{number:02d}", "technical")
    make_user("route21", "technical", is_active=False)
    make_user("route22")
    first = client.get(owners, {"q": "ROUTE"}).json()
    assert first["more"] and len(first["results"]) == 20
    last = client.get(owners, {"q": "route", "page": 2}).json()
    assert not last["more"] and [r["text"] for r in last["results"]] == ["route20"]

    Capa.objects.create(
        title="Friday route", problem="Late", origin=CapaOrigin.OTHER, raised_by=lead
    )
    client.force_login(agent)
    params = {"risk": risk.pk, "q": "ROUTE"}
    assert client.get(capas, params).status_code == 403
    client.force_login(tech)
    result = client.get(capas, params).json()
    assert result["results"] == [{"value": str(capa.pk), "text": f"{capa.number} · {capa.title}"}]
    retire(risk, lead)
    assert client.get(capas, params).status_code == 404


def test_register_and_review_keep_input_on_refusal(client, details, lead, tech, no_role, capa):
    client.force_login(lead)
    assert "No service risks yet" in client.get(url("list")).text
    data = {**details, "first_review_on": FRIDAY.isoformat(), "owner": no_role.pk, "capa": capa.pk}
    refused = client.post(url("create"), data)
    assert refused.context["form"].has_error("owner")
    assert data["description"] in refused.text
    assert not ServiceRisk.objects.exists()
    created = client.post(url("create"), {**data, "owner": tech.pk})
    risk = risks.staff_risks(lead).get()
    assert created.url == url("detail", risk)
    assert risk.capa_id == capa.pk

    path = url("review", risk)
    client.force_login(tech)
    data = {
        "expected_revision": risk.revision,
        "changes": "Cover confirmed.",
        "decision": "retire",
        "reason": REASON,
    }
    reviewed = trial(risk, lead)
    stale = client.post(path, data)
    assert risks.STALE in stale.text and data["changes"] in stale.text
    assert risk.reviews.count() == 1
    data["expected_revision"] = reviewed.revision
    assert client.post(path, data).url == url("detail", risk)
    assert client.get(path).url == url("detail", risk)
    assert risks.RETIRED in client.post(path, {**data, "expected_revision": 3}).text
    assert risk.reviews.count() == 2


def test_list_filter_search_and_page_budget(
    client, tech, risk, lead, details, django_assert_max_num_queries
):
    retire(risk, lead)
    client.force_login(tech)
    path = url("list")
    ServiceRisk.objects.bulk_create(
        [
            ServiceRisk(**{**details, "owner": lead, "description": f"Route {n}"}, created_by=lead)
            for n in range(30)
        ]
    )
    with django_assert_max_num_queries(45):
        response = client.get(path)
    assert response.context["page_obj"].paginator.count == 31
    assert len(response.context["page_obj"]) == 25
    assert risk.number not in response.text
    for params in (
        {"q": risk.number},
        {"q": "FRIDAY"},
        {"status": "retired"},
        {"assignment": "mine"},
    ):
        assert list(client.get(path, params).context["page_obj"]) == [risk]
    assert not list(client.get(path, {"status": "invalid"}).context["page_obj"])
    assert len(client.get(path, {"status": "active", "page": 2}).context["page_obj"]) == 5
