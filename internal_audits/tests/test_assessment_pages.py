"""External assessment forms and list requests use the same authorized data as the service."""

from datetime import timedelta

import pytest
from django.urls import reverse

from core.models import LabModule
from internal_audits import assessment_services as services
from internal_audits.models import ExternalAssessment, ExternalFinding
from internal_audits.services import laboratory_today
from locations.models import PerformingLaboratory
from nonconformance.models import Source

pytestmark = pytest.mark.django_db


def address(route, *args):
    return reverse(f"internal_audits:{route}", args=args)


def record_visit(actor, *, laboratory=None, days_ago=0, kind="inspection", body="Example board"):
    return services.create_assessment(
        actor=actor,
        kind=kind,
        body=body,
        laboratory=laboratory,
        visited_on=laboratory_today() - timedelta(days=days_ago),
    )


def finding_data(assessment, owner, **fields):
    return {
        "expected_revision": assessment.revision,
        "reference": "Example A.1",
        "statement": "Checklists lacked a second review.",
        "due_on": assessment.visited_on.isoformat(),
        "owner": owner.pk,
        "plan": "Assign a second reviewer.",
        "reason": "Record the example board's finding.",
        **fields,
    }


def test_assessment_list_filters_pages_and_number_search(client, modules_on, sup, tech):
    lab = PerformingLaboratory.objects.create(code="EX", name="Example laboratory")
    visit = record_visit(
        sup, laboratory=lab, days_ago=10, kind="accreditation", body="Example accreditation board"
    )
    services.add_finding(
        actor=sup,
        assessment=visit,
        **{
            **finding_data(visit, tech),
            "due_on": visit.visited_on,
            "owner": tech,
        },
    )
    other = record_visit(sup)
    ExternalAssessment.objects.bulk_create(
        [
            ExternalAssessment(
                kind="inspection", body="Sample body", visited_on=visit.visited_on, created_by=sup
            )
            for _ in range(24)
        ]
    )
    client.force_login(tech)
    url = address("assessment-list")
    page = client.get(url)
    assert page.status_code == 200
    assert page.context["page_obj"][0] == other
    assert page.context["page_obj"].paginator.num_pages == 2
    assert len(client.get(url, {"page": 2}).context["page_obj"]) == 1
    for filters in (
        {"q": visit.number.lower()},
        {"q": "accreditation board"},
        {"laboratory": lab.pk, "kind": "accreditation", "show": "overdue"},
    ):
        narrowed = client.get(url, filters)
        assert list(narrowed.context["page_obj"]) == [visit]
        assert b"1 overdue" in narrowed.content
    invalid = client.get(url, {"laboratory": "not-a-laboratory"})
    assert b"These filters cannot be applied" in invalid.content
    assert not invalid.context["page_obj"].object_list
    assert f'href="{address("assessment-create")}"'.encode() not in page.content


def test_forms_keep_input_refuse_stale_changes_and_enforce_state(client, modules_on, admin, tech):
    client.force_login(admin)
    entered = {
        "kind": "inspection",
        "body": "Example standards board",
        "visited_on": laboratory_today().isoformat(),
    }
    assert client.post(address("assessment-create"), entered).status_code == 302
    visit = ExternalAssessment.objects.get()
    add = address("external-finding-add", visit.pk)
    submitted = finding_data(visit, tech)
    invalid = client.post(add, {**submitted, "due_on": "2000-01-01"})
    assert "due_on" in invalid.context["form"].errors
    assert submitted["plan"] in invalid.content.decode()
    result = client.post(add, submitted, headers={"X-VR-Form": "1"})
    finding = ExternalFinding.objects.get(assessment=visit)
    assert result.status_code == 204
    assert result["HX-Redirect"] == address("assessment-detail", visit.pk)

    edit = address("external-finding-edit", visit.pk, finding.pk)
    completed = address("external-finding-complete", visit.pk, finding.pk)
    refused = client.post(edit, {**submitted, "plan": "Another plan."})
    assert services.STALE in refused.context["form"].non_field_errors()
    assert b"Another plan." in refused.content

    visit.refresh_from_db()
    result = client.post(
        completed,
        {
            "expected_revision": visit.revision,
            "completion_note": "Second review recorded.",
            "reason": "The example board accepted the response.",
        },
    )
    assert result.status_code == 302
    assert result["Location"] == address("assessment-detail", visit.pk)
    assert client.get(edit).status_code == 302
    detail = client.get(address("assessment-detail", visit.pk))
    assert b"Second review recorded." in detail.content
    assert b"Completed" in detail.content
    assert f'href="{completed}"'.encode() not in detail.content


def test_staff_reads_and_module_gate_cover_every_route(client, modules_on, sup, tech, portal):
    visit = record_visit(sup)
    finding = services.add_finding(
        actor=sup,
        assessment=visit,
        **{**finding_data(visit, tech), "due_on": visit.visited_on, "owner": tech},
    )
    list_and_detail = [address("assessment-list"), address("assessment-detail", visit.pk)]
    forms = [
        address("assessment-create"),
        address("assessment-edit", visit.pk),
        address("external-finding-add", visit.pk),
        *[
            address(f"external-finding-{action}", visit.pk, finding.pk)
            for action in ("edit", "complete", "withdraw", "nc", "capa")
        ],
    ]
    client.force_login(tech)
    for route in list_and_detail:
        assert client.get(route).status_code == 200
    detail = client.get(list_and_detail[1])
    assert f'href="{address("external-finding-add", visit.pk)}"'.encode() not in detail.content
    for route in forms:
        for method in (client.get, client.post):
            assert method(route).status_code == 403

    client.force_login(portal)
    for route in list_and_detail + forms:
        assert client.get(route).status_code == 403

    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    for route in [
        *list_and_detail,
        *forms,
        address("external-link-remove", visit.pk, finding.pk, 1),
    ]:
        assert client.get(route).status_code == client.post(route).status_code == 404


def test_owner_lookup_is_scoped_and_paginated(client, modules_on, aud, tech, portal, make_user):
    inactive = make_user("choice-inactive", "technical", is_active=False)
    no_role = make_user("choice-norole")
    active = [make_user(f"choice-{n:02}", "technical") for n in range(21)]
    lookup = reverse("lookup", args=["external-assessment-owners"])
    client.force_login(aud)
    first = client.get(lookup, {"q": "choice"}).json()
    second = client.get(lookup, {"q": "choice", "page": 2}).json()
    assert first["more"] and not second["more"]
    returned = {row["value"] for row in first["results"] + second["results"]}
    assert returned == {str(account.pk) for account in active}
    # The form independently rejects values that the lookup wouldn't offer.
    visit = record_visit(aud)
    for owner in (inactive, no_role, portal):
        refused = client.post(address("external-finding-add", visit.pk), finding_data(visit, owner))
        assert "owner" in refused.context["form"].errors
    for reader in (tech, portal):
        client.force_login(reader)
        assert client.get(lookup, {"q": "choice"}).status_code == 403


def test_link_forms_hide_private_detail_and_links_when_module_is_off(
    client, modules_on, sup, tech, aud
):
    visit = record_visit(sup)
    finding = services.add_finding(
        actor=sup,
        assessment=visit,
        **{**finding_data(visit, tech), "due_on": visit.visited_on, "owner": tech},
    )
    visit.refresh_from_db()
    nc_form = address("external-finding-nc", visit.pk, finding.pk)
    capa_form = address("external-finding-capa", visit.pk, finding.pk)
    client.force_login(aud)
    assert client.get(capa_form).status_code == 403
    form = client.get(nc_form).context["form"]
    assert not form["description"].value()
    assert finding.statement not in form["title"].value()
    assert "owner" not in form.fields
    linked = client.post(
        nc_form,
        {
            "expected_revision": visit.revision,
            "title": "Example private follow-up",
            "description": "Check sample records.",
            "severity": "minor",
            "reason": "Private link rationale.",
        },
    )
    assert linked.status_code == 302
    link = finding.links.get()
    assert link.nonconformance.source == Source.EXTERNAL_ASSESSMENT
    detail = address("assessment-detail", visit.pk)
    assert b"Private link rationale." in client.get(detail).content
    remove = address("external-link-remove", visit.pk, finding.pk, link.pk)

    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    body = client.get(detail).content
    assert b"Private link rationale." not in body
    assert link.nonconformance.number.encode() not in body
    for route in (remove, nc_form, capa_form):
        assert client.get(route).status_code == client.post(route).status_code == 404
