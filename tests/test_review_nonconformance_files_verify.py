"""Verification of the file review resolutions on two synthetic shifts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html import unescape
from html.parser import HTMLParser
from re import search
from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection, connections
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import KeptDraft, User
from core import access, preferences
from core.models import AccessRecord, AuditEvent, LabModule, UserPreference
from core.page_docs import document_for_route
from desk.tests.test_kept_typing import browser_for
from desk.tests.test_review_jobs_account_and_drawn_page import during_page
from nonconformance import services, views
from nonconformance.models import FileDownload, Nonconformance, RecordFile
from nonconformance.tests import conftest as fixtures
from nonconformance.tests import test_files as files
from nonconformance.tests.test_review_kept_typing_nonconformance import (
    PostedControls,
    keep_page,
    ready_to_close,
)

pytestmark = pytest.mark.django_db(transaction=True)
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


def route(name, *ids):
    return reverse("nonconformance:" + name, args=ids)


def submit(session, name, ids, **values):
    url = route(name, *ids)
    drawn = PostedControls(session.get(url)).values
    response = session.post(url, {**drawn, **values})
    assert response.status_code == 302, (name, response.context["form"].errors)
    assert response.url == route("detail", ids[0])


class MainText(HTMLParser):
    """Text and links an operator can read in the main panel, apart from the Help drawer."""

    def __init__(self, response):
        super().__init__()
        assert response.status_code == 200
        self.links = []
        self.words = []
        self.in_foot = False
        self.in_drawn_time = False
        self.feed(files.main(response))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.links.append(attrs.get("href"))
        if tag == "footer" and "vr-record-foot" in (attrs.get("class") or "").split():
            self.in_foot = True
        if tag == "time" and self.in_foot:
            self.in_drawn_time = True

    def handle_endtag(self, tag):
        if tag == "footer":
            self.in_foot = False
        if tag == "time":
            self.in_drawn_time = False

    def handle_data(self, data):
        if word := " ".join(data.split()):
            # The record foot says when the page was drawn; two drawings can straddle a minute.
            self.words.append("(time drawn)" if self.in_drawn_time else word)


def panels(response):
    main = MainText(response)
    return {"links": main.links, "text": main.words}


@pytest.mark.parametrize(
    ("change", "atomic_requests"),
    [
        ("actions", False),
        ("links", False),
        ("close", False),
        ("reopen", False),
        ("owner", False),
        ("details", False),
        ("investigation", False),
        ("impact", False),
        ("withdraw", False),
        pytest.param(
            "withdraw",
            True,
            marks=pytest.mark.xfail(
                strict=True, reason="Known limit: ATOMIC_REQUESTS readings are READ COMMITTED"
            ),
        ),
    ],
)
def test_record_controls_panels_and_history_share_the_initial_reading(
    owned, agent, lead, tech, plain_ticket, change, atomic_requests, monkeypatch
):
    monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", atomic_requests)
    [stored] = files.add(agent, owned)
    nc = ready_to_close(files.fresh(owned), agent)
    if change == "reopen":
        nc = services.close(actor=lead, nc=nc, expected_revision=nc.revision, note="Shift closed.")
    reader = browser_for(tech if change == "owner" else lead)
    writer = browser_for(lead if change in {"close", "reopen", "owner", "withdraw"} else agent)
    url = route("detail", nc.pk)
    before = reader.get(url)

    def change_record():
        if change == "actions":
            submit(
                writer,
                "action-add",
                [nc.pk],
                reason="Confirm the replacement meets requirements.",
                description="Verify new logger",
                assignee=agent.pk,
                due_on=(timezone.localdate() + timedelta(days=1)).isoformat(),
            )
        elif change == "links":
            submit(
                writer,
                "ticket-link",
                [nc.pk],
                ticket=plain_ticket.number,
                reason="Review the original request.",
            )
        elif change == "withdraw":
            submit(writer, "file-withdraw", [nc.pk, stored.pk], reason="Recorder replaced.")
        elif change == "close":
            submit(
                writer,
                "close",
                [nc.pk],
                note="Shift check completed.",
                confirm_username=lead.username,
                confirm_password=fixtures.PASSWORD,
            )
        elif change == "reopen":
            submit(writer, "reopen", [nc.pk], reason="Review another reading.")
        elif change == "owner":
            submit(writer, "owner", [nc.pk], owner=tech.pk, reason="Next shift.")
        elif change == "investigation":
            submit(
                writer,
                "investigation",
                [nc.pk],
                reason="Record the investigation findings.",
                containment="Held sample rack.",
                root_cause="Probe disconnected.",
                similar_cases="No similar examples.",
            )
        elif change == "impact":
            submit(
                writer,
                "impact",
                [nc.pk],
                reason="Document the results review.",
                impact="not_applicable",
                impact_assessment="Equipment exercise only.",
            )
        else:
            submit(writer, "edit", [nc.pk], title="Second shift review", reason="Clarified title.")

    if change == "withdraw":
        # The file list has been materialized, and History is about to be read.
        during = during_page(views, "_history", change_record, lambda: reader.get(url))
    else:
        # The root revision has been fetched, and the related queries have yet to run.
        during = during_page(
            views, "_record_or_404", change_record, lambda: reader.get(url), before=False
        )
    after = reader.get(url)
    assert after.context["nc"].revision > before.context["nc"].revision
    previous = panels(before)
    latest = panels(after)
    assert previous != latest
    if change == "owner":
        assert route("files-add", nc.pk) not in previous["links"]
        assert route("files-add", nc.pk) in latest["links"]
        assert "Read only" in previous["text"] and "Read only" not in latest["text"]
    if change == "actions":
        assert (
            route("close", nc.pk) in previous["links"]
            and route("close", nc.pk) not in latest["links"]
        )
        assert after.context["open_count"] == 1 and not after.context["nc"].effectiveness
    if change == "links":
        assert plain_ticket.number in latest["text"]
        ticket = writer.get(reverse("desk:request-detail", args=[plain_ticket.pk]))
        assert url in MainText(ticket).links
    if change in {"close", "reopen"}:
        assert (route("reopen", nc.pk) in latest["links"]) == (change == "close")
    if change == "withdraw":
        [listed] = during.context["files"]
        titles = [event["title"] for event in during.context["history"]]
        assert (listed.withdrawn_at is not None) == ("File withdrawn" in titles), (
            f"Files shows withdrawn={listed.withdrawn_at is not None}; History shows {titles}"
        )
    assert panels(during) == previous


@pytest.mark.parametrize("when", ["before-account", "after-account"])
def test_supervisor_controls_follow_when_the_record_reader_is_loaded(owned, agent, tech, when):
    [stored] = files.add(agent, owned)
    reader = browser_for(tech)
    url = route("detail", owned.pk)
    controls = {
        route("files-add", owned.pk),
        route("file-withdraw", owned.pk, stored.pk),
        route("file-downloads", owned.pk),
        route("edit", owned.pk),
        route("owner", owned.pk),
    }

    def promote():
        from django.contrib.auth.models import Group

        User.objects.get(pk=tech.pk).groups.add(Group.objects.get(name="supervisor"))

    # Just before the view opens its snapshot, or after its account is read but before
    # the record, panel controls and history are computed.
    hook = "one_reading" if when == "before-account" else "_detail_page"
    baseline = reader.get(url)
    assert controls.isdisjoint(MainText(baseline).links)
    observed = during_page(views, hook, promote, lambda: reader.get(url))
    links = set(MainText(observed).links)
    assert (controls & links) == (controls if when == "before-account" else set())
    assert controls <= set(MainText(reader.get(url)).links)


def test_record_detail_reads_metadata_in_batches_and_leaves_the_file_draft_for_its_form(
    owned, agent, lead, monkeypatch
):
    user = browser_for(lead)
    detail = route("detail", owned.pk)
    adding = route("files-add", owned.pk)
    note = "Reading from the synthetic night shift"
    typed = {"description": note, "reason": "Preserve the supporting evidence."}
    keep_page(user, lead, user.get(adding), typed)
    held = KeptDraft.objects.get(user=lead)
    marks = UserPreference.objects.filter(user=lead, key=preferences.WHATS_NEW_KEY)
    marks.delete()
    before_downloads = FileDownload.objects.count()
    before_access = AccessRecord.objects.count()
    assert user.head(detail).status_code == 200 and not marks.exists()
    writes = []
    save = preferences.save_if_absent

    def observe_save(*args, **kwargs):
        writes.append(connection.in_atomic_block)
        return save(*args, **kwargs)

    monkeypatch.setattr(preferences, "save_if_absent", observe_save)
    assert user.get(detail).status_code == 200
    assert writes == [False] and marks.count() == 1

    def reads():
        with CaptureQueriesContext(connection) as queries:
            assert user.get(detail).status_code == 200
        return [
            entry["sql"].lower()
            for entry in queries
            if entry["sql"].lstrip().upper().startswith("SELECT")
        ]

    files.add(agent, owned)
    one = reads()
    for _ in range(2):
        files.add(agent, owned, files=[files.log_file("day.txt"), files.log_file("night.txt")])
    many = reads()
    assert len(many) == len(one)
    assert sum('from "core_labmodule"' in query for query in many) == 1
    assert not any("nonconformance_recordfileblob" in query for query in many)
    held.refresh_from_db()
    assert held.taken_at is None and held.values == typed
    assert PostedControls(user.get(adding)).values["description"] == note
    assert (
        FileDownload.objects.count() == before_downloads
        and AccessRecord.objects.count() == before_access
    )


def test_first_shell_does_not_overwrite_another_tabs_mark(owned, lead):
    first, second = browser_for(lead), browser_for(lead)
    url = route("detail", owned.pk)
    marks = UserPreference.objects.filter(user=lead, key=preferences.WHATS_NEW_KEY)
    assert not marks.exists()
    saved = []

    def other_visit():
        assert second.get(reverse("whats-new")).status_code == 200
        row = marks.get()
        saved.append((row.pk, row.value, row.updated_at))

    result = during_page(views, "_history", other_visit, lambda: first.get(url))
    assert result.status_code == 200
    row = marks.get()
    assert [(row.pk, row.value, row.updated_at)] == saved


def test_failed_first_record_render_discards_the_pending_seen_mark(owned, lead, monkeypatch):
    session = browser_for(lead)
    marks = UserPreference.objects.filter(user=lead, key=preferences.WHATS_NEW_KEY)
    assert not marks.exists()
    render = views.render

    def stop_after_render(*args, **kwargs):
        render(*args, **kwargs)
        raise RuntimeError("Synthetic unfinished record page")

    with monkeypatch.context() as change:
        change.setattr(views, "render", stop_after_render)
        with pytest.raises(RuntimeError, match="Synthetic unfinished record page"):
            session.get(route("detail", owned.pk))
    assert not marks.exists()
    assert session.get(route("detail", owned.pk)).status_code == 200 and marks.exists()


def test_record_switch_and_its_links_follow_the_request_then_the_next_visit(owned, lead):
    session = browser_for(lead)
    url = route("detail", owned.pk)

    def disable():
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)

    finishing = during_page(views, "_history", disable, lambda: session.get(url))
    assert finishing.status_code == 200
    assert route("files-add", owned.pk) in MainText(finishing).links
    assert session.get(url).status_code == 404
    assert session.get(route("files-add", owned.pk)).status_code == 404


def test_file_form_carries_the_revision_of_when_the_form_was_opened(owned, agent, lead):
    # Adapted (coordinator): the record page's help now says what the product says (docs/product.md,
    # detail.json "Stale forms"): a form carries the record's revision as it stood when the form
    # was opened, and a change after that is refused.
    reader, writer = browser_for(agent), browser_for(lead)
    record = reader.get(route("detail", owned.pk))
    adding = route("files-add", owned.pk)
    assert adding in MainText(record).links
    submit(
        writer,
        "files-add",
        [owned.pk],
        reason="Preserve the supporting evidence.",
        description="Other shift",
        files=SimpleUploadedFile("second.txt", b"Shift B"),
    )
    drawn = PostedControls(reader.get(adding)).values
    assert int(drawn["expected_revision"]) == files.fresh(owned).revision
    assert int(drawn["expected_revision"]) > record.context["nc"].revision
    submit(
        writer,
        "files-add",
        [owned.pk],
        reason="Preserve the supporting evidence.",
        description="Third shift",
        files=SimpleUploadedFile("third.txt", b"Shift C"),
    )
    response = reader.post(
        adding,
        {
            **drawn,
            "reason": "Preserve the supporting evidence.",
            "description": "Morning copy",
            "files": SimpleUploadedFile("morning.txt", b"A"),
        },
    )
    assert response.status_code == 200
    assert services.STALE in response.context["form"].non_field_errors()


def test_closed_add_form_notice_accounts_for_a_supervisors_file_withdrawal(owned, agent, lead):
    [stored] = files.add(agent, owned)
    nc = ready_to_close(files.fresh(owned), agent)
    closed = services.close(actor=lead, nc=nc, expected_revision=nc.revision, note="Checked.")
    supervisor = browser_for(lead)
    returned = supervisor.get(route("files-add", closed.pk), follow=True)
    assert returned.redirect_chain == [(route("detail", closed.pk), 302)]
    notice = " ".join(str(message) for message in returned.context["messages"])
    assert notice
    submit(supervisor, "file-withdraw", [closed.pk, stored.pk], reason="Use the later log.")
    assert files.fresh(closed).is_closed and files.fresh(stored).withdrawn_at
    assert (
        "closed nonconformance does not change" not in notice.lower()
        or "withdraw" in notice.lower()
    ), notice


def test_withdrawal_reason_is_kept_in_the_audit(owned, agent, lead):
    # Adapted (coordinator): the docs now say a withdrawal keeps its reason (no longer "as typed");
    # like every reason in the module it is kept without its outer spaces.
    [stored] = files.add(agent, owned)
    note = "  First shift\n  Second shift  "
    submit(browser_for(lead), "file-withdraw", [owned.pk, stored.pk], reason=note)
    event = AuditEvent.objects.get(action="nonconformance.file_withdrawn")
    assert event.reason == note.strip()


def test_text_file_help_accounts_for_a_plain_text_copy_of_an_instrument_xml_export(owned, agent):
    session = browser_for(agent)
    url = route("files-add", owned.pk)
    help_text = session.get(url).text.lower()
    response = session.post(
        url,
        {
            "reason": "Preserve the supporting evidence.",
            "expected_revision": owned.revision,
            "description": "Text copy of instrument export",
            "files": SimpleUploadedFile(
                "instrument-export.txt", b'<?xml version="1.0"?>\n<temperature>4</temperature>\n'
            ),
        },
    )
    assert not RecordFile.objects.exists() and response.status_code == 200
    errors = response.context["form"].errors["files"]
    assert any("markup" in error for error in errors)
    assert "whatever it holds" not in help_text or "markup" in help_text, errors


def test_too_many_files_are_refused_at_once_without_naming_one(owned, agent):
    # Adapted (coordinator): files-add.json now says too many files, or files too large together,
    # are refused all at once without naming one; this checks that, and that nothing is stored.
    with override_settings(
        ATTACHMENT_MAX_FILES=2, ATTACHMENT_MAX_FILE_BYTES=4, ATTACHMENT_MAX_ENTRY_BYTES=20
    ):
        response = browser_for(agent).post(
            route("files-add", owned.pk),
            {
                "reason": "Preserve the supporting evidence.",
                "expected_revision": owned.revision,
                "description": "Three readings",
                "files": [
                    SimpleUploadedFile(name, data)
                    for name, data in (
                        ("day.txt", b"1"),
                        ("night.txt", b"2"),
                        ("longer.txt", b"12345"),
                    )
                ],
            },
        )
    assert response.status_code == 200 and not RecordFile.objects.exists()
    errors = response.context["form"].errors["files"]
    assert any("at most 2 files" in error for error in errors), errors
    assert not any("longer.txt:" in error for error in errors), errors


def test_paging_help_explains_that_an_in_flight_write_can_repeat_a_visible_row(owned, lead):
    url = route("file-downloads", owned.pk)
    response = browser_for(lead).get(url)
    assert response.status_code == 200
    guide = document_for_route("nonconformance:file-downloads")
    tips = guide["good_to_know"]
    for tip in tips:
        if "never moves a row" in tip.lower():
            assert tip in response.text
            assert any(
                phrase in " ".join(tips).lower()
                for phrase in (
                    "already being",
                    "in progress",
                    "in flight",
                    "under way",
                    "being recorded",
                    "being written",
                    "overlap",
                )
            ), tip


def test_next_page_keeps_the_download_ids_but_reads_the_current_person_and_file(owned, agent, lead):
    [stored] = files.add(agent, owned)
    operator = browser_for(agent)
    supervisor = browser_for(lead)
    download = route("file-download", owned.pk, stored.pk)
    listing = route("file-downloads", owned.pk)
    oldest = operator.get(download)
    assert oldest.status_code == 200
    FileDownload.objects.bulk_create(
        [FileDownload(account=agent, nonconformance=owned, file=stored) for _ in range(25)]
    )
    first = supervisor.get(listing)
    next_link = search(r'href="([^"]+)" rel="next"', first.text)
    assert next_link and first.context["page_obj"].paginator.count == 26
    newest = operator.get(download)
    assert newest.status_code == 200
    User.objects.filter(pk=agent.pk).update(first_name="Morgan", last_name="Shift")
    submit(supervisor, "file-withdraw", [owned.pk, stored.pk], reason="New reading available.")
    second = supervisor.get(listing + unescape(next_link[1]))
    [row] = second.context["page_obj"].object_list
    assert row.request_ref == oldest["X-Request-ID"]
    visible = MainText(second).words
    assert "Morgan Shift" in visible and "Withdrawn" in visible
    assert newest["X-Request-ID"] not in visible


@pytest.mark.xfail(
    strict=True,
    reason="Known limit (docs/architecture.md): a demonstration reset between the read and "
    "the deferred row restarts the ids of the account, the record and the file",
)
def test_demo_reset_keeps_a_download_with_its_actual_person_file_and_record(
    client, make_user, monkeypatch
):
    """Two demo generations. Both people are supervisors in their own generation."""
    monkeypatch.setenv("DEMO_PASSWORD", uuid4().hex)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("reset_demo", interactive=False, verbosity=0)
    original_record = RecordFile.objects.get().nonconformance
    previous = make_user("review_first_shift", "supervisor")
    content = b"Morning logger check."
    [original] = files.add(
        previous, original_record, files=[files.log_file("morning.txt", content)]
    )
    client.force_login(previous)
    client.raise_request_exception = False
    write = access.write

    def new_generation():
        try:
            call_command("reset_demo", interactive=False, verbosity=0)
            person = make_user("review_second_shift", "supervisor")
            other_record = (
                Nonconformance.objects.exclude(pk=original_record.pk)
                .exclude(status="closed")
                .order_by("pk")
                .first()
            )
            assert other_record
            files.add(
                person, other_record, files=[files.log_file("afternoon.txt", b"Evening check.")]
            )
        finally:
            connections.close_all()

    def after_file_read(request, records):
        if any(isinstance(row, FileDownload) for row in records):
            with ThreadPoolExecutor(1) as worker:
                worker.submit(new_generation).result(timeout=60)
        return write(request, records)

    monkeypatch.setattr(access, "write", after_file_read)
    result = client.get(route("file-download", original_record.pk, original.pk))
    if result.status_code != 200:
        assert result.content != content
        assert not FileDownload.objects.filter(request_ref=result["X-Request-ID"]).exists()
        return

    assert result.content == content
    ledger = browser_for(User.objects.get(username="demo_supervisor"))
    listing = ledger.get(route("file-downloads", original_record.pk))
    rendered = MainText(listing)
    assert result["X-Request-ID"] in rendered.words
    [row] = listing.context["page_obj"].object_list
    assert row.person.username in rendered.words and row.file.original_name in rendered.words
    assert (row.person.username, row.file.original_name, row.file.nonconformance_id) == (
        previous.username,
        original.original_name,
        row.nonconformance_id,
    )
