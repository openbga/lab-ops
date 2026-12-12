"""Review a system's calls using the reviewer's access at the time of each reading."""

from datetime import timedelta

import pytest
from django.utils import timezone

from audit_review.models import Source, WorkspaceUse
from core.models import LabModule
from inbound.models import Activity, Scope
from inbound.services import connect, issue_token, revoke_token
from links.models import ExternalSystem, SystemKind
from locations.models import Region, RegionCountry
from nonconformance.models import Nonconformance, Severity
from nonconformance.models import Source as QualitySource
from taxonomy.models import RequestCategory

from .conftest import enable_limits, review_permission
from .test_reviews import form_data
from .test_workspace import event, export_rows, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def connected_token(make_user):
    admin = make_user("api-administrator", "admin")
    system = ExternalSystem.objects.create(
        key="example-system", name="=Example system", kind=SystemKind.OTHER
    )
    connection = connect(actor=admin, system_id=system.pk)
    token, credential = issue_token(
        actor=admin,
        connection_id=connection.pk,
        scopes=Scope.values,
        expires_at=timezone.now() + timedelta(days=10),
    )
    return admin, token, credential


def record(token, operation, scope, outcome, status, request_ref, **targets):
    return Activity.objects.create(
        token=token,
        operation=operation,
        scope=scope,
        outcome=outcome,
        status=status,
        request_ref=request_ref,
        **targets,
    )


def test_api_calls_are_independently_authorized_and_export_safe(
    client, reviewer, agent, connected_token, clinic, make_ticket
):
    admin, token, credential = connected_token
    ticket = make_ticket(clinic, "Synthetic subject withheld from history")
    changed = record(
        token,
        "links.write",
        Scope.LINKS,
        "changed",
        200,
        "api-change",
        ticket_ids=[ticket.pk],
        idempotency_key="opaque-caller-key",
    )
    event(
        token.connection.account, changed, action="inbound.changed", request_ref=changed.request_ref
    )
    record(token, "links.write", Scope.LINKS, "replayed", 200, "api-retry", ticket_ids=[ticket.pk])
    record(token, "links.find", Scope.LINKS, "read", 200, "api-read", ticket_ids=[ticket.pk])
    record(token, "links.find", Scope.LINKS, "refused", 403, "api-denied")
    record(token, "capabilities", "", "read", 200, "api-capabilities")
    revoke_token(actor=admin, token_id=token.pk, reason="Rotate after check")

    client.force_login(agent)
    for name in ("inbound", "inbound-export"):
        assert client.get(url(name)).status_code == 403
    assert not WorkspaceUse.objects.exists()

    client.force_login(reviewer)
    response = client.get(url("inbound"))
    assert response.status_code == 200 and response.context["total"] == 5
    assert b"Audit review: inbound API" in response.content
    assert b"System" in response.content and token.pk.hex[:8].encode() in response.content

    queries = {
        "system": token.connection.system_id,
        "organization": clinic.pk,
        "action": Scope.LINKS,
        "outcome": Activity.Outcome.CHANGED,
        "ticket": ticket.number,
    }
    filtered = client.get(url("inbound", **queries))
    assert filtered.context["total"] == 1
    result = client.get(filtered.context["export_url"])
    header, row = export_rows(result)
    assert dict(zip(header[1:], row[1:], strict=True)) == {
        "System": "'=Example system",
        "System key": "example-system",
        "Token ID": str(token.pk),
        "Operation": "links.write",
        "Scope": "Find and link tickets",
        "Outcome": "Changed",
        "HTTP status": "200",
        "Records": ticket.number,
        "Request ID": "api-change",
    }
    for body in (response.content.decode(), result.content.decode()):
        for secret in (credential, token.digest, ticket.subject, changed.idempotency_key):
            assert secret not in body

    assert client.get(url("inbound", action="capabilities")).context["total"] == 1
    assert b"api-change" in client.get(url("changes-export", action="inbound.changed")).content
    usage = WorkspaceUse.objects.get(source=Source.INBOUND, kind="exported")
    assert usage.filters == {
        **{key: str(value) for key, value in queries.items()},
        "ticket": str(ticket.pk),
    }
    uses = client.get(url("uses-export")).content.decode()
    assert "System: =Example system" in uses
    assert "Outcome: Changed" in uses


def test_a_batch_leaves_every_reading_when_one_target_moves_or_access_is_revoked(
    client, reviewer, connected_token, clinic, make_ticket
):
    _, token, _ = connected_token
    north = Region.objects.create(name="Northern service")
    RegionCountry.objects.create(region=north, country="CA")
    clinic.country = "CA"
    clinic.save()
    visible = make_ticket(clinic)
    moved = make_ticket(clinic)
    changed = record(
        token,
        "links.batch",
        Scope.LINKS,
        "changed",
        200,
        "batch-change",
        ticket_ids=[visible.pk, moved.pk],
    )
    event(
        token.connection.account, changed, action="inbound.changed", request_ref=changed.request_ref
    )
    event(
        token.connection.account,
        visible,
        action="test.inbound_domain_change",
        request_ref=changed.request_ref,
    )
    record(
        token,
        "links.find",
        Scope.LINKS,
        "read",
        200,
        "list-read",
        ticket_ids=[visible.pk, moved.pk],
    )
    record(token, "orders.read", Scope.ORDERS, "read", 200, "single-read", ticket_ids=[visible.pk])
    enable_limits(reviewer, north)
    client.force_login(reviewer)
    first = client.get(url("inbound", organization=clinic.pk))
    assert first.context["total"] == 3
    assert client.get(url("inbound", ticket=moved.number)).context["total"] == 2
    assert b"batch-change" in client.get(url("changes-export")).content

    moved.region = None
    moved.save(update_fields=["region"])
    assert client.get(url("inbound", ticket=moved.number)).context["total"] == 0
    body = client.get(first.context["export_url"]).content.decode()
    assert "single-read" in body and "list-read" not in body and "batch-change" not in body
    assert moved.number not in client.get(url("uses-export")).content.decode()
    changes = client.get(url("changes-export")).content
    assert b"batch-change" not in changes and b"Test inbound domain change" not in changes

    reviewer.user_permissions.remove(review_permission())
    assert client.get(first.context["export_url"]).status_code == 403


def test_restricted_targets_are_checked_even_without_region_limits(
    client, agent, connected_token, clinic, category, make_ticket
):
    _, token, _ = connected_token
    ticket = make_ticket(clinic)
    changed = record(
        token,
        "links.write",
        Scope.LINKS,
        "changed",
        200,
        "before-restriction",
        ticket_ids=[ticket.pk],
    )
    event(
        token.connection.account, changed, action="inbound.changed", request_ref=changed.request_ref
    )
    agent.user_permissions.add(review_permission())
    client.force_login(agent)
    page = client.get(url("inbound"))
    assert page.context["total"] == 1
    assert client.get(url("inbound", ticket=ticket.number)).context["total"] == 1

    RequestCategory.objects.filter(pk=category.pk).update(is_restricted=True)
    rejected = client.get(url("inbound", ticket=ticket.number))
    assert b"No ticket has this number" in rejected.content
    assert b"before-restriction" not in client.get(page.context["export_url"]).content
    assert b"before-restriction" not in client.get(url("changes-export")).content
    assert ticket.number not in client.get(url("uses-export")).content.decode()


def test_disabled_nonconformance_history_is_retained_without_disclosure(
    client, reviewer, connected_token
):
    _, token, _ = connected_token
    quality = Nonconformance.objects.create(
        number="NC-000549",
        title="Synthetic nonconformance title",
        description="Synthetic quality details",
        source=QualitySource.INTERNAL,
        severity=Severity.MINOR,
        raised_by=token.connection.account,
    )
    changed = record(
        token, "nc.open", Scope.NC_OPEN, "changed", 201, "quality-change", nc_ids=[quality.pk]
    )
    event(
        token.connection.account, changed, action="inbound.changed", request_ref=changed.request_ref
    )
    event(
        token.connection.account,
        quality,
        action="nonconformance.raised",
        request_ref=changed.request_ref,
    )
    record(token, "nc.read", Scope.NC_READ, "refused", 404, "quality-refused")
    record(token, "capabilities", "", "read", 200, "capabilities-read")
    module, _ = LabModule.objects.update_or_create(
        key="nonconformance", defaults={"is_enabled": True, "revision": 1}
    )

    client.force_login(reviewer)
    page = client.get(url("inbound"))
    assert page.context["total"] == 3
    assert quality.number.encode() in client.get(page.context["export_url"]).content
    assert b"quality-change" in client.get(url("changes-export")).content

    LabModule.objects.filter(pk=module.pk).update(is_enabled=False)
    assert client.get(url("inbound")).context["total"] == 1
    body = client.get(page.context["export_url"]).content
    assert b"capabilities-read" in body
    assert b"quality-change" not in body and b"quality-refused" not in body
    assert quality.number.encode() not in body and quality.title.encode() not in body
    assert b"quality-change" not in client.get(url("changes-export")).content
    assert Activity.objects.count() == 3

    LabModule.objects.filter(pk=module.pk).update(is_enabled=True)
    assert client.get(url("inbound")).context["total"] == 3


def test_a_signed_review_can_record_that_it_examined_inbound_calls(client, reviewer):
    client.force_login(reviewer)
    response = client.post(url("review-create"), form_data(reviewer, examined=[Source.INBOUND]))
    assert response.status_code == 302
    review = client.get(response["Location"])
    [(label, href)] = review.context["examined_links"]
    assert label == "Inbound API" and href.startswith(url("inbound"))
