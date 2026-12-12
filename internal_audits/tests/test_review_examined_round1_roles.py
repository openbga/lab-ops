"""Navigation and form contracts for staff working on a synthetic in-progress audit."""

from datetime import timedelta
from html import unescape

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import AUDIT_CAPABILITY
from core import modules
from internal_audits import services
from internal_audits.models import ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import add, record_args
from internal_audits.tests.test_pages import form_inputs, main, url
from nonconformance import capa_services
from nonconformance import services as nc_services
from teams import services as team_services

pytestmark = pytest.mark.django_db


@pytest.fixture
def inactive(make_user):
    return make_user("review_inactive", "technical", is_active=False)


@pytest.mark.parametrize(
    ("audience", "status"),
    [
        ("anonymous", 302),
        ("inactive", 302),
        ("no_role", 403),
        ("portal", 403),
        ("tech", 200),
        ("agent", 200),
        ("manager", 200),
        ("sup", 200),
        ("admin", 200),
        ("aud", 200),
        ("aud2", 200),
    ],
)
def test_external_record_page_access(client, request, running, lis, aud, audience, status):
    row = go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis),
        reason="Cite the external evidence.",
    )
    if audience != "anonymous":
        client.force_login(request.getfixturevalue(audience))
    address = reverse("link_records:link-detail", args=[row.link_id])
    for method in ("get", "head", "post"):
        response = getattr(client, method)(address)
        assert response.status_code == status, method
        if method == "head":
            assert not response.content
        elif status == 200:
            assert row.note in unescape(main(response))
            assert url("detail", running.pk) in main(response)
        else:
            assert row.note not in unescape(response.content.decode())


@pytest.fixture
def numbered_target(request, running, sup, make_document):
    if request.param == "document":
        return "documents", "document", make_document(effective=False)
    if request.param == "capa":
        target = capa_services.raise_capa(
            actor=sup, title="Synthetic review", problem="Timing of checks.", origin="audit"
        )
    else:
        target = nc_services.raise_nonconformance(
            actor=sup,
            title="Synthetic check",
            description="Review.",
            source="audit",
            severity="minor",
        )
    return "nonconformance", "quality", target


def switch_off(admin, key):
    modules.set_enabled(
        actor=admin, key=key, enabled=False, expected_revision=1, reason="Synthetic pause."
    )


@pytest.mark.parametrize("numbered_target", ["nc", "capa", "document"], indirect=True)
def test_add_form_explains_target_module_switched_off(client, running, aud, admin, numbered_target):
    """The page help promises a reason identifying the module which is no longer in use."""
    key, kind, target = numbered_target
    address = url("examined-add", running.pk)
    client.force_login(aud)
    drawn = client.get(address)
    assert kind in dict(drawn.context["form"].fields["kind"].choices)
    switch_off(admin, key)
    response = client.post(
        address,
        {**form_inputs(drawn), "kind": kind, "number": target.number, "note": "Synthetic note"},
    )
    assert response.status_code == 200
    assert not ExaminedRecord.objects.filter(audit=running).exists()
    errors = list(response.context["form"].errors.values())
    assert any("module is not in use" in message for field in errors for message in field), errors


@pytest.mark.parametrize("numbered_target", ["nc", "capa", "document"], indirect=True)
def test_remove_form_respects_target_module_switched_off(
    client, running, aud, admin, numbered_target
):
    key, kind, target = numbered_target
    row = add(aud, running, kind, target.number)
    address = url("examined-remove", running.pk, row.pk)
    client.force_login(aud)
    drawn = client.get(address)
    switch_off(admin, key)
    response = client.post(address, {**form_inputs(drawn), "reason": "Synthetic correction."})
    assert response.status_code == 200
    assert "module is not in use" in main(response)
    assert fresh(row).removed_at is None
    assert fresh(running).revision == int(form_inputs(drawn)["expected_revision"])


def test_internal_audits_switch_between_add_page_and_save(client, running, aud, admin, make_ticket):
    address = url("examined-add", running.pk)
    ticket = make_ticket()
    client.force_login(aud)
    drawn = client.get(address)
    switch_off(admin, "internal_audits")
    response = client.post(
        address, {**form_inputs(drawn), "kind": "ticket", "number": ticket.number}
    )
    assert response.status_code == 404
    assert not ExaminedRecord.objects.filter(audit=running).exists()


def test_statement_and_current_grant_control_the_panel_actions(client, make_audit, aud, sup, lis):
    audit = make_audit(auditors=[aud])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    row = go(
        services.link_examined_record,
        sup,
        audit,
        **record_args(lis),
        reason="Cite the external evidence.",
    )
    address = url("detail", audit.pk)
    actions = [
        url("examined-add", audit.pk),
        url("examined-record", audit.pk),
        url("examined-remove", audit.pk, row.pk),
        url("files-add", audit.pk),
    ]
    client.force_login(aud)

    def recording_links():
        page = client.get(address)
        assert page.status_code == 200
        assert row.note in unescape(main(page))
        return [link for link in actions if f'href="{link}"' in main(page)]

    assert recording_links() == []
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    assert recording_links() == actions
    CapabilityEnd.objects.create(
        user=aud,
        permission=aud.user_permissions.get(codename=AUDIT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )
    assert recording_links() == []
    assert all(client.get(link).status_code == 403 for link in actions)


def test_panel_count_and_history_follow_current_team_membership(
    client, running, make_ticket, sup, aud, quality_team
):
    visible = add(sup, running, "ticket", make_ticket().number)
    ticket = make_ticket(restricted=True, subject="Synthetic bench register")
    team_only = add(sup, running, "ticket", ticket.number, note="Checked the bench register.")
    client.force_login(aud)
    address = url("detail", running.pk)

    def check(expected):
        page = client.get(address)
        assert list(page.context["live_examined"]) == expected
        assert (ticket.subject in main(page)) == (team_only in expected)
        events = [
            item
            for item in page.context["history"]
            if item["title"] == "Added to what was examined"
        ]
        assert len(events) == len(expected)
        assert any(ticket.number in item["detail"] for item in events) == (team_only in expected)

    check([visible])
    membership = team_services.add_member(actor=sup, team=quality_team, user=aud)
    check([visible, team_only])
    team_services.remove_member(actor=sup, membership=membership, reason="Rotation finished.")
    check([visible])


def test_removing_an_auditor_between_form_and_save_preserves_their_typing(
    running, aud, sup, make_ticket
):
    editor, planner = Client(), Client()
    editor.force_login(aud)
    planner.force_login(sup)
    address = url("examined-add", running.pk)
    drawn = editor.get(address)
    plan = planner.get(url("plan", running.pk))
    form = plan.context["form"]
    submitted = {
        name: field.value()
        for name in form.fields
        if (field := form[name]).value() not in (None, "")
    }
    submitted.update(auditors=[], reason="The rotation ended.")
    changed = planner.post(url("plan", running.pk), submitted)
    assert changed.status_code == 302, changed.context["form"].errors
    ticket = make_ticket()
    response = editor.post(
        address,
        {
            **form_inputs(drawn),
            "kind": "ticket",
            "number": ticket.number,
            "note": "Typed before rotation.",
        },
    )
    assert response.status_code == 200
    assert services.STALE in main(response)
    assert "Typed before rotation." in main(response)
    assert not ExaminedRecord.objects.filter(audit=running).exists()
