"""Round-two checks for the evidence seen by staff and recorded at closing."""

import hashlib
import re
from html import unescape
from html.parser import HTMLParser

import pytest
from django.test import Client
from django.urls import reverse
from django.utils.html import strip_tags

from accounts import confirmation
from links import services as link_services
from links.tests.conftest import lis as lis
from nonconformance import capa_services, services, signing
from nonconformance.models import CapaActionState, CapaEvidenceFile
from nonconformance.tests import conftest as people
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_signed_closing import NcKind, hidden, page_of

pytestmark = pytest.mark.django_db

admin = people.admin
agent = people.agent
clinic = people.clinic
group = people.group
lead = people.lead
lead2 = people.lead2
make_user = people.make_user
module_on = people.module_on
no_role = people.no_role
plain_category = people.plain_category
plain_static_storage = people.plain_static_storage
plain_ticket = people.plain_ticket
portal = people.portal
quick_password_hasher = people.quick_password_hasher
tech = people.tech
ctx = plan.ctx
helper = plan.helper
manager = evidence.manager
world = evidence.world


class ListText(HTMLParser):
    """Visible text of individual list items, keeping nested evidence in its own item."""

    def __init__(self, html):
        super().__init__()
        self.started = []
        self.rows = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.started.append([])

    def handle_endtag(self, tag):
        if tag == "li" and self.started:
            self.rows.append(" ".join("".join(self.started.pop()).split()))

    def handle_data(self, data):
        if self.started:
            self.started[-1].append(data)


def signed_panel(html):
    panel = html.split('id="closing-heading"', 1)[1]
    return panel.split("<summary>What was signed</summary>", 1)[1].split("</details>", 1)[0]


def sign_from(client, url, drawn):
    result = client.post(
        url,
        {
            **hidden(drawn),
            "note": "Reviewed the linked records.",
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert result.status_code == 302
    return client.get(result.url)


def test_nonconformance_closing_keeps_the_reviewed_scheme_with_each_record(
    client, ctx, plain_ticket, lis
):
    nc = NcKind(ctx, plain_ticket)
    current = nc.record()
    contents = b"Courier receipt for the returned packages.\n"
    (stored,) = services.add_files(
        reason="Support the investigation with evidence.",
        actor=nc.owner,
        nc=current,
        expected_revision=current.revision,
        description="Returned packages",
        files=[evidence.log_file("receipt.txt", contents)],
    )
    digest = hashlib.sha256(contents).hexdigest()
    assert stored.sha256 == digest
    number = "RET-236"
    rows = []
    for scheme, label in (("Receiving", ""), ("Handover", "Courier manifest")):
        record = nc.record()
        rows.append(
            services.link_record(
                reason="Include the record reviewed.",
                actor=nc.owner,
                nc=record,
                expected_revision=record.revision,
                system=lis,
                record_type="shipment",
                identifier=number,
                identifier_scheme=scheme,
                display_label=label,
                role="reviewed",
            )
        )
    client.force_login(nc.closer)
    drawn = client.get(nc.url())
    assert drawn.status_code == 200
    visible = [item for item in ListText(page_of(drawn)).rows if number in item]
    assert len(visible) == 2
    for item, row in zip(visible, rows, strict=True):
        for value in (row.link.display_label, number, row.link.identifier_scheme, lis.name):
            assert value in item
    detail = sign_from(client, nc.url(), drawn)
    [closing] = detail.context["closings"]
    assert closing.intact
    [signed_file] = closing.signed["files"]
    assert signed_file["sha256"] == digest
    assert digest in page_of(drawn) and digest in signed_panel(page_of(detail))
    references = closing.signed["records"]
    assert [(r["scheme"], r["identifier"], r["label"]) for r in references] == [
        ("", nc.external.link.identifier, nc.external.link.display_label),
        ("Receiving", number, number),
        ("Handover", number, "Courier manifest"),
    ]
    link = rows[1].link
    link_services.update_link(
        actor=nc.owner,
        link_id=link.pk,
        expected_revision=link.revision,
        display_label="Catalogue entry corrected",
        reason="New catalogue wording.",
    )
    refreshed = client.get(reverse(nc.detail_url_name, args=[nc.pk]))
    archive = signed_panel(page_of(refreshed))
    assert [item for item in ListText(archive).rows if number in item] == visible
    assert "Catalogue entry corrected" not in archive


def test_nonconformance_signer_can_distinguish_system_and_scheme_containing_commas(
    client, ctx, plain_ticket, lis
):
    nc = NcKind(ctx, plain_ticket)
    number = "SHIP-409"
    sources = (
        ("dispatch", "Dispatch registry", "North, incoming"),
        ("north-dispatch", "Dispatch registry, North", "incoming"),
    )
    for code, name, scheme in sources:
        system = link_services.create_system(actor=ctx.admin, key=code, name=name)
        record = nc.record()
        services.link_record(
            reason="Include the record reviewed.",
            actor=nc.owner,
            nc=record,
            expected_revision=record.revision,
            system=system,
            record_type="shipment",
            identifier=number,
            display_label="Arrival manifest",
            identifier_scheme=scheme,
            role="reviewed",
        )
    client.force_login(nc.closer)
    preview = client.get(nc.url())
    assert preview.status_code == 200
    shown = [item for item in ListText(page_of(preview)).rows if number in item]
    detail = sign_from(client, nc.url(), preview)
    [closing] = detail.context["closings"]
    assert closing.intact
    entries = closing.signed["records"]
    assert {(r["system"], r["scheme"]) for r in entries if r["identifier"] == number} == {
        (name, scheme) for _, name, scheme in sources
    }
    archived = [item for item in ListText(signed_panel(page_of(detail))).rows if number in item]
    assert archived == shown and len(shown) == 2
    assert shown[0] != shown[1], shown


def test_four_evidence_history_entries_keep_the_action_and_link_type_at_the_time(client, world):
    [file] = evidence.add_files(world)
    link = evidence.link_record(
        world, record_type="lot", identifier="LOT-508", display_label="Packing material record"
    )
    evidence.unlink(world, link, reason="Recorded on the other action.")
    evidence.withdraw(world, file, reason="Use the updated scan.")
    old_due = world.action.due_on.isoformat()
    capa_services.update_action(
        actor=world.agent,
        capa=world.capa,
        action=world.action,
        expected_revision=plan.rev(world),
        owner=world.tech,
        kind="preventive",
        description="Review the next shift.",
        due_on=world.action.due_on,
        done_when=world.action.done_when,
        reason="Extend the plan.",
    )
    client.force_login(world.manager)
    response = client.get(reverse("nonconformance:capa-detail", args=[world.capa.pk]))
    assert response.status_code == 200
    events = {item["title"]: item for item in response.context["history"]}
    expected = {
        "Evidence file added": ("Document the completed work.", False),
        "Record linked as evidence": ("Include the supporting record.", True),
        "Evidence record removed": ("Recorded on the other action.", True),
        "Evidence file withdrawn": ("Use the updated scan.", False),
    }
    rendered = page_of(response).split('id="history-heading"', 1)[1]
    for title, (reason, is_link) in expected.items():
        event = events[title]
        assert title in rendered and event["reason"] == reason
        assert "Corrective action" in event["detail"] and old_due in event["detail"]
        assert ("Lot or batch" in event["detail"]) is is_link
        assert event["detail"] in rendered
    for free_text in (
        file.original_name,
        file.description,
        link.link.identifier,
        link.link.display_label,
    ):
        assert free_text not in rendered


@pytest.mark.parametrize("location", ["CAPA", "external link"])
def test_evidence_table_help_agrees_with_the_full_action_text(client, world, location):
    row = evidence.link_record(world)
    ending = "Include the evening pickup."
    description = ("Check the dispatch manifest before each handover. " * 4) + ending
    assert len(description) - len(ending) > 160
    capa_services.update_action(
        actor=world.agent,
        capa=world.capa,
        action=world.action,
        expected_revision=plan.rev(world),
        owner=world.tech,
        kind=world.action.kind,
        due_on=world.action.due_on,
        done_when=world.action.done_when,
        description=description,
        reason="Clarify the last handover.",
    )
    if location == "CAPA":
        url, heading, section_title = (
            reverse("nonconformance:capa-detail", args=[world.capa.pk]),
            'aria-labelledby="evidence-heading"',
            "Evidence",
        )
    else:
        url, heading, section_title = (
            reverse("link_records:link-detail", args=[row.link_id]),
            "CAPA evidence",
            "CAPA evidence",
        )
    client.force_login(world.tech)
    response = client.get(url)
    assert response.status_code == 200
    table = page_of(response).split(heading, 1)[1].split("</table>", 1)[0]
    assert description in unescape(strip_tags(table))
    guide = response.context["page_documentation"]
    section = next(section for section in guide["sections"] if section["title"] == section_title)
    assert "shortened to 160 characters" not in str(section)


def test_closed_notice_matches_withdrawal_controls_for_readers_and_supervisors(client, ctx, lis):
    evidence.closable(ctx)
    plan.close(ctx)
    file = CapaEvidenceFile.objects.get(action=ctx.action)
    url = reverse("nonconformance:capa-detail", args=[ctx.capa.pk])
    withdraw = evidence.route_url(ctx, "withdraw", stored=file)
    for user in (ctx.tech, ctx.lead):
        client.force_login(user)
        main = page_of(client.get(url))
        assert re.search(
            r"supervisor can withdraw one of its evidence files", strip_tags(main), re.I
        )
        assert (withdraw in main) is (user == ctx.lead)
    evidence.withdraw(ctx, file, ctx.lead)
    [closing] = client.get(url).context["closings"]
    assert closing.intact
    assert not closing.signed["actions"][0]["evidence"]["files"][0]["withdrawn"]
    assert plan.fresh(file).is_withdrawn
    plan.reopen(ctx)
    assert "This CAPA is closed" not in page_of(client.get(url))


def test_verification_requires_review_after_a_shared_evidence_label_is_corrected(world):
    link = evidence.link_record(world, display_label="Final signed training record")
    evidence.finished(world)
    verifier = Client()
    verifier.force_login(world.agent)
    verify_url = reverse("nonconformance:capa-action-verify", args=[world.capa.pk, world.action.pk])
    opened = verifier.get(verify_url)
    assert opened.status_code == 200 and link.link.display_label in page_of(opened)

    editor = Client()
    editor.force_login(world.lead)
    url = reverse("link_records:link-edit", args=[link.link_id])
    form = editor.get(url)
    corrected = "Draft training record awaiting signatures"
    changed = editor.post(
        url,
        {
            **hidden(form),
            "display_label": corrected,
            "url": "",
            "reason": "Corrected the register entry.",
        },
    )
    assert changed.status_code == 302
    assert corrected in page_of(verifier.get(verify_url))
    saved = verifier.post(
        verify_url,
        {
            **hidden(opened),
            "result": "verified",
            "note": "Reviewed the final signed training record.",
            "confirm_username": world.agent.username,
            "confirm_password": people.PASSWORD,
        },
    )
    assert (saved.status_code, plan.fresh(world.action).state) == (200, CapaActionState.DONE)
    assert saved.context["form"]["note"].value() == "Reviewed the final signed training record."


@pytest.mark.parametrize("kind", ["capa", "nonconformance"])
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (hashlib.sha256(b"Courier handover").hexdigest(), True),
        ("0" * 64, True),
        ("f" * 64, True),
        ("a" * 63, False),
        ("a" * 65, False),
        ("a" * 63 + "B", False),
        ("F" * 64, False),
        ("0" * 63 + "g", False),
        ("a" * 64 + "\n", False),
        ("０" * 64, False),
        (None, False),
    ],
    ids=[
        "generated",
        "zeros",
        "lowercase-f",
        "short",
        "long",
        "mixed-case",
        "uppercase",
        "non-hex",
        "trailing-newline",
        "unicode-digit",
        "null",
    ],
)
def test_file_checksum_in_each_closing_format(kind, value, expected):
    stored_file = {
        "id": 1,
        "name": "receipt.txt",
        "description": "Signed handover",
        "size": 15,
        "sha256": value,
        "withdrawn": False,
    }
    shape = signing.CLOSING_SHAPES[kind]
    if kind == "capa":
        accepted = signing._shaped(
            {"files": [stored_file], "records": []}, shape["actions"][0]["evidence"]
        )
    else:
        accepted = signing._shaped([stored_file], shape["files"])
    assert accepted is expected


@pytest.mark.xfail(
    strict=True,
    reason="Not applicable: this shape was written only by the unreleased review candidate "
    "2d4a02c of the change that introduced evidence; it was never merged or deployed, so no "
    "closing holds it.",
)
def test_round_one_capa_evidence_with_a_link_is_still_readable():
    """The CAPA writer at 2d4a02c emitted scheme-less references even when a link had a scheme."""
    archived_record = {
        "system": "Courier system",
        "record_type": "Shipment",
        "identifier": "Receipt 007",
        "label": "Returned log",
    }
    evidence_shape = signing.CLOSING_SHAPES["capa"]["actions"][0]["evidence"]
    assert signing._shaped({"files": [], "records": []}, evidence_shape)
    assert signing._shaped({"files": [], "records": [archived_record]}, evidence_shape)
