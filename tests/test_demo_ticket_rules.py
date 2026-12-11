"""Only a new synthetic demonstration gets the illustrative routing policy."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from accounts.models import User
from core.models import Lab
from decision_tables.models import DecisionTableVersion
from desk.models import EntryKind, RequestEntry
from desk.services import add_entry
from request_forms import definition
from request_forms.models import RequestTemplate
from request_forms.services import create_request_with_form
from routing.models import Event, Outcome, Rule, RuleRun
from routing.services import retire_rule

pytestmark = pytest.mark.django_db


@pytest.fixture
def demo_environment(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "Synthetic demonstration only 2026!")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)


def test_new_demo_routes_portal_forms_and_keeps_the_reply_note_private(demo_environment):
    call_command("seed_demo", verbosity=0)
    assert list(Rule.objects.values_list("current__event", flat=True)) == [
        Event.CREATED,
        Event.CLIENT_REPLY,
        Event.ELAPSED,
    ]
    # Policy is published after the story. Nothing changes retroactively.
    assert not RuleRun.objects.exists()
    table = DecisionTableVersion.objects.get()
    client = User.objects.get(username="demo_client")
    form = RequestTemplate.objects.get(key="urgent-pickup")
    ticket = create_request_with_form(
        actor=client,
        client=client.client,
        site=client.client.sites.get(code="WEST"),
        template=form,
        expected_definition=definition.token(form),
        values={
            "ready-at": timezone.now() + timedelta(hours=2),
            "container-count": 2,
            "site-contact": "Example front desk",
            "labels-confirmed": True,
        },
        channel="portal",
        first_entry_kind=EntryKind.REPLY,
    )
    assert ticket.priority == "high"
    assert ticket.team.slug == "logistics"
    run = RuleRun.objects.get(request=ticket)
    assert run.table_version == table and run.table_row.number == 3
    assert run.outcome == Outcome.APPLIED
    add_entry(
        actor=client,
        request=ticket,
        kind=EntryKind.REPLY,
        body="Please collect at reception.",
        expected_revision=ticket.revision,
    )
    note = RequestEntry.objects.get(request=ticket, kind=EntryKind.NOTE)
    assert "latest pickup instructions" in note.body
    assert note.author_id != client.pk
    assert RuleRun.objects.get(request=ticket, event=Event.CLIENT_REPLY).noted
    retire_rule(
        actor=User.objects.get(username="demo_admin"),
        rule=run.rule,
        reason="The demonstration team wants a different policy.",
        expected_revision=1,
    )
    call_command("seed_demo", verbosity=0)
    assert Rule.objects.count() == 3
    assert Rule.objects.get(pk=run.rule_id).retired
    assert DecisionTableVersion.objects.count() == 1


def test_an_existing_lab_receives_no_example_policy(demo_environment):
    Lab.objects.create(pk=1, name="Example Reference Laboratory")
    call_command("seed_demo", verbosity=0)
    assert not Rule.objects.exists()
    assert not DecisionTableVersion.objects.exists()
