"""The record named on a removal retry and the full action on past extension requests."""

from datetime import timedelta
from html import unescape

import pytest
from django.urls import reverse
from django.utils.html import strip_tags

from links.tests.conftest import lis as lis
from nonconformance import capa_services
from nonconformance.tests import conftest as people
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls
from nonconformance.tests.test_signed_closing import page_of
from tests.test_review_capa_evidence_confirm import signed_in_as

pytestmark = pytest.mark.django_db

admin = people.admin
agent = people.agent
clinic = people.clinic
lead = people.lead
lead2 = people.lead2
make_user = people.make_user
module_on = people.module_on
no_role = people.no_role
plain_static_storage = people.plain_static_storage
portal = people.portal
quick_password_hasher = people.quick_password_hasher
tech = people.tech
ctx = plan.ctx
helper = plan.helper


def removal_fields(response, row):
    fields = PostedControls(response).values
    facts = page_of(response).split("<dt>Identifier</dt>", 1)[1].split("</dd>", 1)[0]
    text = unescape(strip_tags(facts))
    assert row.link.identifier in text and row.link.identifier_scheme in text
    assert response.context["evidence_link"].pk == row.pk
    return fields


@pytest.mark.parametrize("peer_removes", ["neighbour", "selected"])
def test_removal_retry_keeps_the_exact_evidence_reference_and_original_revision(
    ctx, lis, peer_removes
):
    evidence.opened(ctx, second=True)
    scheme = "Dock & route"
    # Use the same label for adjacent records, one with a different number of internal spaces.
    identifiers = ["Receipt <A>   64", "Receipt <A>  64"]
    target, neighbour = [
        evidence.link_record(
            ctx, identifier=value, identifier_scheme=scheme, display_label="Receipt"
        )
        for value in identifiers
    ]
    carried = evidence.link_record(
        ctx,
        actor=ctx.helper,
        action=ctx.second,
        identifier=identifiers[0],
        identifier_scheme=scheme,
        display_label="Receipt",
    )
    assert carried.link_id == target.link_id
    reviewer = signed_in_as(ctx.tech)
    colleague = signed_in_as(ctx.lead)
    url = evidence.route_url(ctx, "unlink", row=target)
    initial = removal_fields(reviewer.get(url), target)
    missing = reviewer.post(url, initial)
    assert missing.status_code == 200 and "reason" in missing.context["form"].errors
    retry = removal_fields(missing, target)
    revision = plan.rev(ctx)
    assert revision == int(retry["expected_revision"]) == int(initial["expected_revision"])

    peer_row = target if peer_removes == "selected" else neighbour
    peer_url = evidence.route_url(ctx, "unlink", row=peer_row)
    reason = "Moved to the dispatch register."
    saved = colleague.post(
        peer_url, {**removal_fields(colleague.get(peer_url), peer_row), "reason": reason}
    )
    assert saved.status_code == 302
    my_reason = "Retire the duplicate receiving reference."
    refused = reviewer.post(url, {**retry, "reason": my_reason})
    assert refused.status_code == 200
    returned = removal_fields(refused, target)
    assert (
        returned["reason"] == my_reason
        and returned["expected_revision"] == retry["expected_revision"]
    )
    assert plan.rev(ctx) == revision + 1
    assert plan.fresh(carried).removed_at is None

    if peer_removes == "selected":
        assert capa_services.EVIDENCE_GONE in refused.context["form"].non_field_errors()
        assert reviewer.get(url).status_code == 404
        assert plan.fresh(target).removal_reason == reason
        assert plan.fresh(neighbour).removed_at is None
    else:
        assert capa_services.STALE in refused.context["form"].non_field_errors()
        assert plan.fresh(target).removed_at is None
        fresh = removal_fields(reviewer.get(url), target)
        assert int(fresh["expected_revision"]) == revision + 1
        assert reviewer.post(url, {**fresh, "reason": my_reason}).status_code == 302
        assert plan.fresh(target).removal_reason == my_reason
        assert plan.fresh(neighbour).removal_reason == reason
        assert plan.fresh(carried).removed_at is None


def test_past_more_time_rows_keep_the_full_length_multiline_action_and_each_decision(ctx, client):
    ending = "\n\nRetain the <blue> copy & log the evening handover."
    sentence = "Compare the dispatch register with the signed receiving sheet. "
    description = (sentence * 40)[: 2000 - len(ending)] + ending
    assert len(description) == 2000
    plan.investigate(ctx)
    ctx.action = plan.add(ctx, description=description)
    plan.submit(ctx)
    plan.approve(ctx)
    action = plan.fresh(ctx.action)
    first_reason, second_reason = "Awaiting dispatch sheet.", "Checking evening collection."

    def ask(days, reason):
        return capa_services.ask_extension(
            actor=ctx.tech,
            capa=ctx.capa,
            action=action,
            expected_revision=plan.rev(ctx),
            new_due_on=action.due_on + timedelta(days=days),
            reason=reason,
        )

    first = ask(2, first_reason)
    decision = "The register is available today."
    capa_services.decide_extension(
        actor=ctx.lead,
        capa=ctx.capa,
        extension=first,
        expected_revision=plan.rev(ctx),
        decision="refused",
        note=decision,
    )
    second = ask(3, second_reason)
    plan.finish(ctx, action=action)
    assert plan.fresh(first).state == "refused" and plan.fresh(second).state == "lapsed"

    client.force_login(ctx.lead)
    response = client.get(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]))
    assert response.status_code == 200
    section = page_of(response).split('aria-labelledby="extensions-heading"', 1)[1]
    body = section.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    newest, oldest = body.split("<tr>")[1:]
    for row, reason, status in (
        (newest, second_reason, "Lapsed"),
        (oldest, first_reason, "Refused"),
    ):
        header = row.split("</th>", 1)[0]
        lines = unescape(strip_tags(header.replace("<br>", "\n").replace("<br />", "\n"))).strip()
        assert lines == description + "\n" + (ctx.tech.get_full_name() or ctx.tech.username)
        assert reason in row and status in row
        assert "Decide</a>" not in row
    assert first_reason not in newest and decision in oldest
