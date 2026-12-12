"""Confirmation of the revised operator guidance, using synthetic records."""

from concurrent.futures import ThreadPoolExecutor
from html import unescape
from re import search
from xml.etree.ElementTree import Element, tostring

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.urls import reverse

from core.page_docs import document_for_route
from desk.tests.test_kept_typing import browser_for
from nonconformance import services
from nonconformance.models import FileDownload, RecordFile
from nonconformance.tests import conftest as fixtures
from nonconformance.tests import test_files as files
from nonconformance.tests import test_review_round1 as records
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db
owned = files.owned
make_user = fixtures.make_user
agent = fixtures.agent
lead = fixtures.lead
tech = fixtures.tech
module_on = fixtures.module_on
quick_password_hasher = fixtures.quick_password_hasher
plain_ticket = fixtures.plain_ticket
plain_category = fixtures.plain_category
group = fixtures.group
clinic = fixtures.clinic
action = records.action
linked = records.linked
route = records.nc_url


def test_closed_form_messages_match_the_record_help(
    owned, action, linked, agent, lead, plain_ticket
):
    services.finish_action(
        actor=lead,
        nc=owned,
        expected_revision=owned.revision,
        action=action,
        done=True,
        note="Checked the label.",
    )
    [stored] = files.add(agent, owned)
    closed = files.close_record(owned, agent, lead)
    reader = browser_for(lead)
    record_url = route("detail", closed.pk)
    expected = "This nonconformance is closed. A supervisor can reopen it."
    # Adapted (coordinator): the record help no longer quotes one sentence for every form (it says
    # they are refused and say the record is closed); every form, Close included, now gives the
    # shared message, which the rest of this test checks.
    assert reader.get(record_url).status_code == 200
    ticket = reader.get(reverse("desk:request-detail", args=[plain_ticket.pk]))
    assert record_url in files.main(ticket)
    for name, ids in (("reopen", []), ("file-withdraw", [stored.pk])):
        assert reader.get(route(name, closed.pk, *ids)).status_code == 200

    observed = {}
    related = {
        "action-edit": action.pk,
        "action-done": action.pk,
        "action-cancel": action.pk,
        "ticket-unlink": linked.pk,
    }
    for name in (
        "edit",
        "owner",
        "investigation",
        "impact",
        "status",
        "effectiveness",
        "action-add",
        "action-edit",
        "action-done",
        "action-cancel",
        "ticket-link",
        "ticket-unlink",
        "files-add",
        "close",
    ):
        ids = [closed.pk, related[name]] if name in related else [closed.pk]
        response = reader.get(route(name, *ids), follow=True)
        assert response.redirect_chain == [(record_url, 302)], name
        observed[name] = [str(message) for message in response.context["messages"]]
    response = reader.post(
        route("close", closed.pk), {"expected_revision": closed.revision, "note": "Checked."}
    )
    assert response.status_code == 200 and files.fresh(closed).revision == closed.revision
    # Adapted: the closing page shows why the record cannot close, not on its form's errors.
    observed["close POST"] = [response.context["refused"]]
    differences = {name: messages for name, messages in observed.items() if messages != [expected]}
    assert not differences, differences


def test_closed_add_files_help_accounts_for_returning_to_a_kept_form(owned, agent, lead):
    reader = browser_for(agent)
    url = route("files-add", owned.pk)
    note = "Keep the shift's description"
    drawn = keep_page(reader, agent, reader.get(url), {"description": note})
    closed = files.close_record(owned, agent, lead)
    restored = reader.get(url)
    assert restored.status_code == 200
    fields = PostedControls(restored).values
    assert fields["description"] == note
    assert int(fields["expected_revision"]) == int(drawn["expected_revision"]) < closed.revision
    next_visit = reader.get(url, follow=True)
    assert next_visit.redirect_chain == [(route("detail", owned.pk), 302)]
    assert [str(message) for message in next_visit.context["messages"]] == [services.CLOSED]
    guide = document_for_route("nonconformance:files-add")
    access = next(section for section in guide["sections"] if section["title"] == "Access")
    rule = " ".join(access["paragraphs"]).lower()
    assert "opening it returns" not in rule or any(
        word in rule for word in ("kept", "restor", "draft", "typing")
    ), rule


def test_intake_help_matches_an_instruments_text_export(owned, agent):
    sample = Element("temperature", unit="C")
    sample.text = "4"
    client = browser_for(agent)
    url = route("files-add", owned.pk)
    help_text = client.get(url).text
    result = client.post(
        url,
        {
            "reason": "Preserve the supporting evidence.",
            "expected_revision": owned.revision,
            "description": "Instrument temperature export",
            "files": SimpleUploadedFile("shift.txt", tostring(sample)),
        },
    )
    if result.status_code == 200:
        assert result.context["form"].has_error("files")
        assert not RecordFile.objects.filter(nonconformance=owned).exists()
    else:
        assert result.status_code == 302 and result.url == route("detail", owned.pk)
        assert RecordFile.objects.get(nonconformance=owned).content_type == "text/plain"
        assert "text must be plain text, without markup" not in help_text


@pytest.mark.django_db(transaction=True)
def test_pager_reference_allows_a_late_row_to_join_without_moving_any_row(owned, agent, lead):
    [stored] = files.add(agent, owned)
    reader = browser_for(lead)
    url = route("file-downloads", owned.pk)

    def first_page_while_pending():
        try:
            FileDownload.objects.bulk_create(
                [FileDownload(account=lead, nonconformance=owned, file=stored) for _ in range(25)]
            )
            first = reader.get(url)
            assert first.status_code == 200
            link = search(r'href="([^"]+)" rel="next"', first.text)
            assert link and first.context["page_obj"].paginator.count == 26
            return {row.pk for row in first.context["page_obj"]}, url + unescape(link[1])
        finally:
            connection.close()

    oldest = FileDownload.objects.create(account=lead, nonconformance=owned, file=stored)
    with transaction.atomic():
        joining = FileDownload.objects.create(account=agent, nonconformance=owned, file=stored)
        with ThreadPoolExecutor(1) as worker:
            seen, next_url = worker.submit(first_page_while_pending).result(timeout=30)
    second = reader.get(next_url)
    assert second.status_code == 200
    page_two = {row.pk for row in second.context["page_obj"]}
    assert len(seen) == 25 and page_two == {oldest.pk, joining.pk} and seen.isdisjoint(page_two)
    assert "and then moves a row to the next page" not in second.text
