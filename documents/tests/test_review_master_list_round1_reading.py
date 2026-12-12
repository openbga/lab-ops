"""Reading choices carried from an open form to its audit trail and approval."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core import signoffs
from core.models import AuditEvent
from documents import services
from documents.models import Version, VersionFile

from .test_concurrency import in_thread
from .test_reading import add, chosen, post_version
from .test_reviews import approve, at, fresh, new_document, schedule, submit
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("choice,expected", [("no", False), (None, True)])
def test_stale_upload_from_a_second_browser_keeps_then_saves_its_reading_choice(
    module_on, lead, team, pdf, choice, expected
):
    document = new_document(lead, team)
    uploader = browser(lead)
    editor = browser(lead)
    upload_url = reverse("documents:version-add", args=[document.pk])
    edit_url = reverse("documents:edit", args=[document.pk])
    opened = uploader.get(upload_url)
    assert chosen(opened.content.decode()) == ["yes"]
    edit = editor.get(edit_url)
    assert (
        editor.post(
            edit_url,
            {
                "reason": "Correct the details of the synthetic document.",
                "expected_revision": hidden(edit, "expected_revision"),
                "title": "Revised title",
                "owner_team": team.pk,
            },
        ).status_code
        == 302
    )
    answer = {} if choice is None else {"needs_reading": choice}
    refused = post_version(
        uploader, document, pdf, expected_revision=hidden(opened, "expected_revision"), **answer
    )
    assert services.STALE in refused.context["form"].non_field_errors()
    assert chosen(refused.content.decode()) == [choice or "yes"]
    assert not Version.objects.exists() and not VersionFile.objects.exists()
    assert not AuditEvent.objects.filter(action="document.version_added").exists()
    redraw = refused.context["form"]
    result = post_version(
        uploader,
        document,
        pdf,
        expected_revision=redraw["expected_revision"].value(),
        needs_reading=chosen(refused.content.decode())[0],
    )
    assert result.status_code == 302
    assert Version.objects.get().needs_reading is expected
    assert (
        AuditEvent.objects.get(action="document.version_added").after["needs_reading"] is expected
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_uploads_keep_only_the_winners_file_answer_and_event(
    module_on, lead, admin, team, pdf
):
    document = new_document(lead, team)
    revision = document.revision
    ready = Barrier(2)

    def save(actor, answer):
        ready.wait(timeout=15)
        try:
            version = services.add_version(
                actor=actor,
                document=document,
                label=actor.username,
                change_summary="First issue.",
                needs_reading=answer,
                expected_revision=revision,
                upload=pdf,
            )
        except ValidationError as refusal:
            assert refusal.messages == [services.STALE]
            return None
        return version.pk, actor.pk, answer

    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(in_thread(lambda: save(lead, True))),
            pool.submit(in_thread(lambda: save(admin, False))),
        ]
        outcomes = [future.result(timeout=25) for future in futures]
    assert outcomes.count(None) == 1
    pk, actor_id, answer = next(outcome for outcome in outcomes if outcome is not None)
    version = Version.objects.get(document=document)
    event = AuditEvent.objects.get(action="document.version_added")
    assert (version.pk, version.created_by_id, version.needs_reading) == (pk, actor_id, answer)
    assert (event.after["version"], event.actor_id, event.after["needs_reading"]) == (
        pk,
        actor_id,
        answer,
    )
    assert bytes(VersionFile.objects.get(version_id=pk).data) == pdf.data
    assert fresh(document).revision == revision + 1


def test_current_and_earlier_reading_facts_follow_the_version_and_reader(
    module_on, lead, admin, director, tech, agent, policy_approver, team, pdf
):
    document = new_document(lead, team)
    today = services.laboratory_today()
    for label, day, answer in (("A", today - timedelta(days=2), False), ("B", today, True)):
        with at(day):
            version = add(lead, document, pdf, label=label, needs_reading=answer)
            submit(lead, document, version)
            approve(director, document, version)
            schedule(lead, document, version, day)
        signature = fresh(version).approval
        assert signoffs.intact(signature)
        assert signoffs.signed(signature)["record"]["version"]["needs_reading"] is answer
    for user in (lead, admin, director, tech, agent, policy_approver):
        session = browser(user)
        detail = session.get(reverse("documents:detail", args=[document.pk]))
        assert detail.context["current"].label == "B"
        assert detail.context["current"].reading_label == "People need to read it"
        history = [
            e["detail"] for e in detail.context["history"] if e["title"] == "Version uploaded"
        ]
        if user in (lead, admin, director):
            assert history == [
                "Version A, no new reading needed",
                "Version B, people need to read it",
            ]
        else:
            assert history == []
            assert b"Version A, no new reading needed" not in detail.content


def test_raw_sql_refuses_a_missing_answer_and_keeps_the_accepted_value(module_on, lead, team, pdf):
    document = new_document(lead, team)
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="records whether people need to read it"):
            with transaction.atomic():
                cursor.execute(
                    # Adapted (round 1 resolution): an insert leaving the column out takes the
                    # default yes; an explicit NULL is what is refused.
                    """INSERT INTO documents_version
                       (document_id, label, state, change_summary, original_name, extension,
                        content_type, size, sha256, created_by_id, created_at, withdrawal_reason,
                        needs_reading)
                       VALUES (%s, '1', 'draft', 'First issue',
                               %s, %s, %s, %s, %s, %s, now(), '', NULL)""",
                    [
                        document.pk,
                        pdf.name,
                        pdf.extension,
                        pdf.content_type,
                        pdf.size,
                        pdf.sha256,
                        lead.pk,
                    ],
                )
        version = add(lead, document, pdf, needs_reading=False)
        with pytest.raises(DatabaseError, match="cannot be changed"):
            with transaction.atomic():
                cursor.execute(
                    "UPDATE documents_version SET needs_reading = TRUE WHERE id = %s", [version.pk]
                )
        cursor.execute(
            """UPDATE documents_version SET state = 'in_review', submitted_by_id = %s,
               submitted_at = now() WHERE id = %s""",
            [lead.pk, version.pk],
        )
    stored = fresh(version)
    assert stored.state == "in_review" and stored.needs_reading is False


def test_fresh_demo_pairs_reading_with_each_upload_and_each_approval(monkeypatch):
    from io import StringIO
    from uuid import uuid4

    from django.core.management import call_command

    from core import demo

    assert not demo.nonempty_tables()
    monkeypatch.setenv("DEMO_PASSWORD", str(uuid4()))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", str(uuid4()))
    call_command("seed_demo", verbosity=0, stdout=StringIO(), stderr=StringIO())
    versions = Version.objects.select_related("approval")
    assert versions.exists() and versions.filter(approval__isnull=False).exists()
    events = {
        event.after["version"]: event
        for event in AuditEvent.objects.filter(action="document.version_added")
    }
    assert len(events) == versions.count()
    for version in versions:
        assert type(version.needs_reading) is bool
        event = events[version.pk]
        assert event.after["needs_reading"] is version.needs_reading
        assert event.actor_id == version.created_by_id
        if version.approval_id:
            assert signoffs.intact(version.approval)
            signed = signoffs.signed(version.approval)["record"]["version"]
            assert signed["needs_reading"] is version.needs_reading
