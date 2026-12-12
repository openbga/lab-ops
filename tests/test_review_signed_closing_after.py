"""Round-eight regressions for reading individual signed closings."""

import re
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from desk.tests.test_kept_typing import browser_for
from nonconformance import signing
from nonconformance.models import CapaDecision, CapaStatus, Status
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests.test_signed_closing import fresh, page_of
from tests import test_review_signed_closing_end as seventh
from tests import test_review_signed_closing_final as fourth
from tests import test_review_signed_closing_last as sixth
from tests import test_review_signed_closing_verify as second

pytestmark = pytest.mark.django_db

admin = seventh.admin
agent = seventh.agent
archive = seventh.archive
clinic = seventh.clinic
ctx = seventh.ctx
helper = seventh.helper
lead = seventh.lead
lead2 = seventh.lead2
lis = seventh.lis
make_user = seventh.make_user
module_on = seventh.module_on
no_role = seventh.no_role
plain_static_storage = seventh.plain_static_storage
portal = seventh.portal
quick_password_hasher = seventh.quick_password_hasher
ready_record = seventh.ready_record
tech = seventh.tech


def closing_panel(reply, number):
    return (
        page_of(reply).split(f'aria-labelledby="closing-{number}"', 1)[1].split("</section>", 1)[0]
    )


@pytest.fixture(params=["capa", "nonconformance"])
def signed_history(request, ctx, ready_record):
    key = request.param
    record = ready_record(key)
    service, argument, _, detail = fourth.closing_routes(record)
    first_time = timezone.now().replace(microsecond=0) + timedelta(minutes=10)
    # The workflow advances while the signing clock moves backwards.
    signing_times = (first_time, first_time - timedelta(hours=1))
    stored = {}
    for number, signed_at in enumerate(signing_times, start=1):
        if number == 2:
            record = fresh(record)
            record = service.reopen(
                actor=ctx.lead,
                **{argument: record},
                expected_revision=record.revision,
                reason="Review the next shift.",
            )
            if key == "capa":
                plan.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
            else:
                service.change_status(
                    reason="Move to the next stage of the investigation.",
                    actor=ctx.agent,
                    nc=record,
                    expected_revision=record.revision,
                    status=Status.VERIFICATION,
                )
            record = fresh(record)
            with patch.object(timezone, "now", return_value=first_time + timedelta(minutes=5)):
                record = service.record_effectiveness(
                    actor=ctx.agent,
                    **{argument: record},
                    expected_revision=record.revision,
                    result="effective",
                    note="Second shift comparison complete.",
                )
        close, preview = second.closing_operation(record, ctx.lead2)
        note = f"Shift supervisor signed closing {number}."
        with patch.object(timezone, "now", return_value=signed_at):
            close(note=note)
        row = record.closings.get(number=number)
        signature = SignOff.objects.get(pk=row.sign_off_id)
        facts = signoffs.signed(signature)["record"]
        assert signature.signed_at == signed_at and signoffs.intact(signature)
        assert facts == {**preview, "closing": {"number": number, "note": note}}
        stored[number] = (signature, facts)
    reader = browser_for(ctx.helper)
    reader.raise_request_exception = False
    return reader, reverse(detail, args=[record.pk]), stored


def test_reopened_history_shows_the_saved_times_even_when_the_second_signature_is_earlier(
    signed_history,
):
    reader, address, stored = signed_history
    response = reader.get(address)
    assert response.status_code == 200
    assert [c.number for c in response.context["closings"]] == [2, 1]
    for item in response.context["closings"]:
        signature, facts = stored[item.number]
        assert item.intact and item.signed == facts
        panel = closing_panel(response, item.number)
        assert facts["closing"]["note"] in panel and signature.checksum in panel
        assert "<summary>What was signed</summary>" in panel and "Does not match" not in panel
        signed = re.search(
            r'<dt>Signed</dt>\s*<dd[^>]*>\s*<time datetime="([^"]+)">([^<]+)</time>', panel
        )
        assert signed
        displayed_time = datetime.fromisoformat(signed[1])
        assert displayed_time == signature.signed_at
        assert signed[2] == timezone.localtime(displayed_time).strftime("%Y-%m-%d %H:%M %Z")
        check_time = facts["effectiveness"]["at"]
        displayed_check = timezone.localtime(datetime.fromisoformat(check_time))
        assert f'<time datetime="{check_time}">{displayed_check:%Y-%m-%d %H:%M}</time>' in panel
    second_check = datetime.fromisoformat(stored[2][1]["effectiveness"]["at"])
    assert stored[2][0].signed_at < stored[1][0].signed_at < second_check


def assert_only_one_mismatch(reply, bad, stored):
    assert reply.status_code == 200
    other = 3 - bad
    rows = {entry.number: entry for entry in reply.context["closings"]}
    assert not rows[bad].intact and rows[bad].signed == {}
    assert rows[other].intact and rows[other].signed == stored[other][1]
    failed = closing_panel(reply, bad)
    healthy = closing_panel(reply, other)
    assert "Does not match" in failed and "incomplete or contradicts itself" in failed
    assert stored[bad][0].checksum in failed and "<dt>Signed by</dt>" in failed
    assert "<summary>What was signed</summary>" not in failed
    assert stored[bad][1]["closing"]["note"] not in failed
    assert "Does not match" not in healthy and "<summary>What was signed</summary>" in healthy
    assert stored[other][1]["closing"]["note"] in healthy


@pytest.mark.parametrize(
    "stage,error",
    [
        ("checksum", ValueError),
        ("decode", TypeError),
        ("shape", KeyError),
        ("rules", AttributeError),
        ("rules", OverflowError),
        ("decode", RecursionError),
    ],
)
@pytest.mark.parametrize("bad", [2, 1], ids=["latest", "earlier"])
def test_reader_error_within_one_check_leaves_both_closings_on_the_page(
    signed_history, monkeypatch, stage, error, bad
):
    reader, address, stored = signed_history
    owner, name = {
        "checksum": (signoffs, "checksum_of"),
        "decode": (signoffs, "signed"),
        "shape": (signing, "_shaped"),
        "rules": (signing, "_complete"),
    }[stage]
    original = getattr(owner, name)
    signature, facts = stored[bad]
    reached = []

    def read(value, *args):
        if stage == "checksum":
            selected = value == signature.content
        elif stage == "decode":
            selected = value.pk == signature.pk
        else:
            selected = value == facts
        if selected:
            reached.append(True)
            raise error("Synthetic content reader fault")
        return original(value, *args)

    monkeypatch.setattr(owner, name, read)
    reply = reader.get(address)
    assert reached
    assert_only_one_mismatch(reply, bad, stored)


def test_a_read_error_preparing_the_checked_facts_leaves_the_other_closing_visible(
    signed_history, monkeypatch
):
    reader, address, stored = signed_history
    original_check, original_read = signing.closing_holds, signoffs.signed
    checked = set()
    failed = []

    def check(row, *args):
        intact = original_check(row, *args)
        if intact:
            checked.add(row.sign_off_id)
        return intact

    def read(signature):
        if signature.pk == stored[2][0].pk and signature.pk in checked:
            failed.append(True)
            raise ValueError("Synthetic reader fault while preparing the disclosure")
        return original_read(signature)

    monkeypatch.setattr(signing, "closing_holds", check)
    monkeypatch.setattr(signoffs, "signed", read)
    reply = reader.get(address)
    if failed:
        assert_only_one_mismatch(reply, 2, stored)
    else:
        # Reusing the facts already read would avoid a second conversion entirely.
        assert reply.status_code == 200
        for number, (_, facts) in stored.items():
            assert facts["closing"]["note"] in closing_panel(reply, number)


def test_capa_note_heading_matches_the_decision_on_both_disclosures(archive):
    original, _, accepted = archive("nonconformance")
    for count in (0, 1, 2):
        facts = deepcopy(original)
        decision = facts["capa_decision"]
        decision["capas"] = decision["capas"][:count]
        decision["decision"] = CapaDecision.NEEDED.label if count else CapaDecision.NOT_NEEDED.label
        notes = ("Both shifts reviewed the log.", "") if count else ("A one-off incident.",)
        for note in notes:
            decision["note"] = note
            assert accepted(facts)
            for level in (2, 4):
                html = render_to_string(
                    "nonconformance/includes/nc_closing_facts.html",
                    {"facts": facts, "level": level},
                )
                section = html.split(">CAPA decision</dt>", 1)[1].split("</dl>", 1)[0]
                heading = "Note" if count else "Why no CAPA is needed"
                assert ("<dt>Note</dt>" in section) == bool(count and note)
                assert ("<dt>Why no CAPA is needed</dt>" in section) == bool(not count and note)
                if note:
                    assert sixth.fact_value(section, heading) == note
