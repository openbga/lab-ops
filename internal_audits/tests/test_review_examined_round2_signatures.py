"""Signature identities from the public services and installed schema coverage."""

import re

import pytest
from django.db import connection

from core import signoffs
from core.models import SignOff
from internal_audits import services
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs, url

pytestmark = pytest.mark.django_db


def test_current_signatures_bind_each_meaning_to_its_audit_and_its_own_evidence(
    reported_audit, make_audit, manager, sup
):
    first = reported_audit
    (item,) = first.files.all()
    go(services.withdraw_file, sup, first, audit_file=item, reason="Superseded synthetic file.")
    second = make_audit(title="Second synthetic review")
    go(
        services.state_independence,
        sup,
        second,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, second, reason="The audit team is ready to begin.")
    prepare_and_sign(sup, second, summary="No records listed.")

    for audit in (first, second):
        go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
        audit = fresh(audit)
        report = SignOff.objects.get(pk=audit.report_sign_off_id)
        ack = SignOff.objects.get(pk=audit.acknowledgement_sign_off_id)
        assert (report.meaning, ack.meaning) == ("approved", "acknowledged")
        for receipt in (report, ack):
            assert signoffs.intact(receipt)
            facts = signoffs.signed(receipt)["record"]
            assert receipt.record_type == services.SIGNED_RECORD
            assert receipt.record_id == facts["audit"]["id"] == audit.pk
            assert facts["audit"]["number"] == audit.number
            expected_count = 1 if audit == first else 0
            assert len(facts["examined"]) == len(facts["files"]) == expected_count
            if audit == first:
                assert facts["files"][0]["withdrawn"] == (receipt == ack)
        assert signoffs.signed(ack)["record"]["report"]["checksum"] == report.checksum


@pytest.mark.parametrize("route", ["report", "acknowledge"])
def test_signing_form_compares_the_displayed_facts_with_the_intended_audit(
    make_audit, sup, sup2, manager, client, route
):
    audits = [make_audit(title=title) for title in ("Receipt review", "Dispatch review")]
    for audit in audits:
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        go(services.start, sup, audit, reason="The audit team is ready to begin.")
        if route == "acknowledge":
            prepare_and_sign(sup, audit, summary="No findings.")

        else:
            go(
                services.prepare_report,
                sup,
                audit,
                summary="No findings.",
                reason="The team has completed its review.",
            )
    client.force_login(sup2 if route == "report" else manager)
    first, second = [url(route, audit.pk) for audit in audits]
    first_fields = form_inputs(client.get(first))
    second_fields = form_inputs(client.get(second))
    assert first_fields["expected_revision"] == second_fields["expected_revision"]
    assert first_fields["shown_digest"] != second_fields["shown_digest"]
    before = SignOff.objects.count()
    typed = {
        "confirm_username": (sup2 if route == "report" else manager).username,
        "confirm_password": PASSWORD,
    }
    response = client.post(second, {**first_fields, **typed})
    assert response.status_code == 200 and response.context["refused"]
    assert SignOff.objects.count() == before
    assert client.post(second, {**second_fields, **typed}).status_code == 302
    assert SignOff.objects.count() == before + 1


def test_postgres_covers_creating_an_audit_with_its_signatures_already_set():
    # The catalogue records which write operations reach each enabled business trigger.
    # An audit created in its signed state needs the same receipt check as a transition.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger
            WHERE tgrelid = 'internal_audits_audit'::regclass
              AND NOT tgisinternal AND tgenabled IN ('O', 'A')
            """
        )
        triggers = dict(cursor.fetchall())
    assert any("INSERT" in definition for definition in triggers.values()), (
        f"Audit insert has no receipt guard among {sorted(triggers)}"
    )


def test_postgres_checks_whose_record_and_which_meaning_a_receipt_names():
    # Inspect the installed functions. A receipt can have the two evidence sections and
    # still name a different audit, another kind of record, or the other signing step.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT p.proname, p.prosrc, EXISTS (
                SELECT 1 FROM pg_trigger t
                WHERE t.tgfoid = p.oid AND t.tgrelid = 'internal_audits_audit'::regclass
                  AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A')
            ) FROM pg_proc p
            WHERE p.pronamespace = current_schema()::regnamespace AND p.prokind = 'f'
            """
        )
        definitions = cursor.fetchall()
    # Follow SQL helpers so moving a check out of the trigger body preserves coverage.
    sources = {}
    roots = set()
    for name, source, is_trigger in definitions:
        sources[name] = sources.get(name, "") + " " + source.lower()
        if is_trigger:
            roots.add(name)
    visited = set()
    while roots:
        name = roots.pop()
        if name not in visited:
            visited.add(name)
            calls = set(re.findall(r"\b(\w+)\s*\(", sources[name]))
            roots.update(calls.intersection(sources).difference(visited))
    functions = " ".join(sources[name] for name in visited)
    dimensions = ("record_type", "record_id", "meaning")
    missing = [field for field in dimensions if field not in functions]
    assert missing == [], f"Audit receipt checks do not consult {missing}"
