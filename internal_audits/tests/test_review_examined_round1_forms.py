"""Form rendering after a record is unavailable, and ordinary ticket category changes."""

import pytest
from django.http import Http404

from desk import services as desk_services
from internal_audits import services
from internal_audits.models import ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_pages import form_inputs, main, url

pytestmark = pytest.mark.django_db


def test_unavailable_record_response_retains_only_the_removal_reason(
    client, running, aud, make_ticket, monkeypatch
):
    """Exercise the error renderer with a public ticket and a stubbed missing-record result."""
    ticket = make_ticket(subject="Synthetic equipment request")
    row = go(
        services.add_examined,
        aud,
        running,
        kind="ticket",
        number=ticket.number,
        reason="Support the audit conclusions.",
    )
    client.force_login(aud)
    address = url("examined-remove", running.pk, row.pk)
    page = client.get(address)

    def unavailable(**kwargs):
        raise Http404

    monkeypatch.setattr(services, "remove_examined", unavailable)
    reason = "Correction from the morning round."
    answer = client.post(address, {**form_inputs(page), "reason": reason})
    assert answer.status_code == 200
    assert services.EXAMINED_GONE in main(answer)
    assert answer.context["form"]["reason"].value() == reason
    assert fresh(row).removed_at is None
    assert ticket.subject not in main(answer)
    assert {
        "target_in_title": ticket.number in answer.context["page_title"],
        "cancel": answer.context["cancel_url"],
    } == {"target_in_title": False, "cancel": page.context["cancel_url"]}


@pytest.mark.parametrize(
    "starts_restricted", [False, True], ids=["becomes-restricted", "becomes-open"]
)
def test_auditor_add_form_uses_current_ticket_category(
    client, running, aud, sup, make_ticket, starts_restricted
):
    ticket = make_ticket(restricted=starts_restricted)
    other = make_ticket(restricted=not starts_restricted)
    client.force_login(aud)
    address = url("examined-add", running.pk)
    form = form_inputs(client.get(address))
    desk_services.update_properties(
        actor=sup,
        request=ticket,
        expected_revision=ticket.revision,
        priority=ticket.priority,
        category=other.category,
        reason="Correcting the example category.",
    )
    response = client.post(address, {**form, "kind": "ticket", "number": ticket.number})
    rows = ExaminedRecord.objects.filter(audit=running)
    if starts_restricted:
        assert response.status_code == 302
        assert rows.get().request_id == ticket.pk
    else:
        assert response.status_code == 200
        assert response.context["form"].errors["number"] == [services.NO_TICKET]
        assert not rows.exists()


@pytest.mark.django_db(transaction=True)
def test_ticket_reassignment_waits_until_the_examined_row_commits(
    running, aud, sup, make_ticket, quality_team
):
    from django.db import transaction

    from desk.tests.test_review_assignment_lock_order_verify3 import Session

    ticket = make_ticket()
    original_team = ticket.team_id
    assert original_team != quality_team.pk

    def reassign():
        desk_services.assign(
            actor=sup,
            request=ticket,
            expected_revision=ticket.revision,
            team=quality_team,
            reason="Move the ordinary request to the quality desk.",
        )

    with transaction.atomic():
        row = go(
            services.add_examined,
            aud,
            running,
            kind="ticket",
            number=ticket.number,
            reason="Support the audit conclusions.",
        )
        worker = Session(reassign).start()
        waiting = worker.waiting_or_ended()
        before_commit = fresh(ticket).team_id
    assert worker.join() == "done", worker.error
    assert waiting == "waiting" and before_commit == original_team
    assert fresh(ticket).team_id == quality_team.pk
    assert fresh(row).request_id == ticket.pk


def test_examining_does_not_add_a_backlink_to_numbered_record_pages(
    client, running, sup, aud, tech, make_ticket, make_document
):
    from django.urls import reverse

    from nonconformance import capa_services
    from nonconformance import services as nc_services

    nc = nc_services.raise_nonconformance(
        actor=sup,
        title="Synthetic instrument drift",
        description="Reviewed monthly readings.",
        source="equipment",
        severity="minor",
    )
    capa = capa_services.raise_capa(
        actor=sup,
        title="Synthetic maintenance check",
        problem="Review adjustment intervals.",
        origin="audit",
    )
    targets = [
        ("ticket", make_ticket(), "desk:request-detail"),
        ("quality", nc, "nonconformance:detail"),
        ("quality", capa, "nonconformance:capa-detail"),
        ("document", make_document(), "documents:detail"),
    ]
    client.force_login(tech)
    for kind, target, route in targets:
        go(
            services.add_examined,
            aud,
            running,
            kind=kind,
            number=target.number,
            reason="Support the audit conclusions.",
        )
        page = client.get(reverse(route, args=[target.pk]))
        assert page.status_code == 200
        assert running.number not in main(page)
        assert f'href="{url("detail", running.pk)}"' not in main(page)
    on_audit = main(client.get(url("detail", running.pk)))
    for _, target, route in targets:
        assert f'href="{reverse(route, args=[target.pk])}"' in on_audit
