"""The findings list's "mine-overdue" filter (what the My work dashboard's findings row counts):
open findings of audits the reader is named on, as an auditor or as the manager, whose response
date is before today."""

from datetime import timedelta

import pytest
from django.utils import timezone

from internal_audits import services
from internal_audits.models import Finding
from internal_audits.tests.conftest import go
from internal_audits.tests.test_pages import record, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def start_audit(make_audit, sup):
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Correction", other_classes="Observation"
    )

    def start(*, auditors=(), **changes):
        audit = make_audit(auditors=auditors, **changes)
        for auditor in (sup, *auditors):
            go(
                services.state_independence,
                auditor,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        return go(services.start, sup, audit, reason="The audit team is ready to begin.")

    return start


def finding(audit, actor, *, due, **changes):
    """A finding recorded with a future response date, then dated `due` (days from today) as the
    list reads it: a service refuses a date already past."""
    made = record(audit, actor, respond_by=timezone.localdate() + timedelta(days=30))
    Finding.objects.filter(pk=made.pk).update(
        respond_by=None if due is None else timezone.localdate() + timedelta(days=due), **changes
    )
    return made


def rows(client, **params):
    response = client.get(url("finding-list"), {"show": "mine-overdue", **params})
    assert response.status_code == 200
    return list(response.context["page_obj"])


def test_lists_open_overdue_findings_of_audits_the_reader_is_named_on(
    client, start_audit, sup, aud, manager, tech
):
    audit = start_audit(auditors=[aud])  # manager: `manager`
    overdue = finding(audit, sup, due=-1)
    for reader in (aud, manager, sup):
        client.force_login(reader)
        assert [row.pk for row in rows(client)] == [overdue.pk], reader.username
    client.force_login(tech)  # a staff account named on no audit
    assert rows(client) == []


def test_only_open_findings_past_their_response_date_count(client, start_audit, sup, aud):
    audit = start_audit(auditors=[aud])
    overdue = finding(audit, sup, due=-5)
    finding(audit, sup, due=0)  # due today is not yet overdue
    finding(audit, sup, due=3)  # not yet due
    finding(audit, sup, due=None)  # no response date
    finding(
        audit,
        sup,
        due=-2,
        closed_at=timezone.now(),
        closed_by=sup,
        closure_note="Carried out and checked.",
    )  # closed
    withdrawn = finding(audit, sup, due=-2)
    go(services.withdraw_finding, sup, audit, finding=withdrawn, reason="Duplicate.")
    client.force_login(aud)
    assert [row.pk for row in rows(client)] == [overdue.pk]


def test_findings_of_audits_the_reader_is_not_named_on_are_left_out(
    client, start_audit, sup, aud, tech
):
    mine = start_audit(auditors=[aud])
    other = start_audit(manager=tech)
    ours = finding(mine, sup, due=-1)
    theirs = finding(other, sup, due=-1)
    client.force_login(aud)
    assert [row.pk for row in rows(client)] == [ours.pk]
    client.force_login(tech)  # manager of the other audit only
    assert [row.pk for row in rows(client)] == [theirs.pk]
    # The list's own overdue view still shows both to anyone.
    client.force_login(aud)
    response = client.get(url("finding-list"), {"show": "overdue"})
    assert {row.pk for row in response.context["page_obj"]} == {ours.pk, theirs.pk}
