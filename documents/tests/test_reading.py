"""Whether people need to read each new version: recorded once by the supervisor who uploads it
(services.add_version, the upload form), shown to the approver, signed with the version, shown on
the document's page and history, kept by the database (migration 0003). Synthetic data only."""

import re
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.forms import READING_CHOICES, VersionForm
from documents.models import READING_LABELS, Version
from tests.signing_helpers import history_fields, signing_data

from .conftest import PASSWORD
from .test_review_pages import text_of
from .test_reviews import approve, at, fresh, in_effect, new_document, schedule, submit

YES = "People need to read it"
NO = "No new reading needed"
UNKNOWN = "Not recorded: uploaded before this was asked"


@pytest.fixture
def document(module_on, lead, team):
    return new_document(lead, team)


def add(lead, document, pdf, label="1", **kwargs):
    document = fresh(document)
    return services.add_version(
        actor=lead,
        document=document,
        label=label,
        change_summary="A change.",
        upload=pdf,
        expected_revision=document.revision,
        **kwargs,
    )


def add_url(document):
    return reverse("documents:version-add", args=[document.pk])


def post_version(client, document, pdf, **fields):
    data = {
        "label": "1",
        "change_summary": "First issue.",
        "expected_revision": fresh(document).revision,
        "upload": SimpleUploadedFile("glucose.pdf", bytes(pdf.data), "application/pdf"),
        **fields,
    }
    return client.post(add_url(document), data)


def chosen(html):
    """The values of the reading radios that are checked in `html`."""
    radios = re.findall(r"<input[^>]*name=\"needs_reading\"[^>]*>", html)
    assert len(radios) == 2, radios
    return [re.search(r'value="([^"]*)"', r).group(1) for r in radios if " checked" in r]


# ------------------------------------------------------------------------------ the service


@pytest.mark.django_db
def test_a_version_records_whether_people_need_to_read_it(document, lead, pdf):
    assert add(lead, document, pdf).needs_reading is True  # yes unless said otherwise
    first = Version.objects.get()
    assert first.needs_reading is True
    services.withdraw_version(
        actor=lead,
        document=fresh(document),
        version_id=first.pk,
        reason="Wrong file.",
        expected_revision=fresh(document).revision,
    )
    assert add(lead, document, pdf, "2", needs_reading=False).needs_reading is False
    assert fresh(Version.objects.get(label="2")).needs_reading is False
    assert Version.objects.get(label="1").needs_reading is True


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["yes", "no", None, 1, 0, "", "true"])
def test_a_reading_answer_that_is_not_a_bool_is_refused(document, lead, pdf, value):
    with pytest.raises(ValidationError) as caught:
        add(lead, document, pdf, needs_reading=value)
    assert "needs_reading" in caught.value.error_dict
    assert not Version.objects.exists()
    assert not AuditEvent.objects.filter(action="document.version_added").exists()


@pytest.mark.django_db
def test_the_labels_say_each_answer():
    assert Version(needs_reading=True).reading_label == YES
    assert Version(needs_reading=False).reading_label == NO
    assert Version(needs_reading=None).reading_label == UNKNOWN
    assert READING_LABELS == {True: YES, False: NO, None: UNKNOWN}


@pytest.mark.django_db
@pytest.mark.parametrize("answer", [True, False])
def test_the_audit_event_carries_the_answer(document, lead, pdf, answer):
    add(lead, document, pdf, needs_reading=answer)
    event = AuditEvent.objects.get(action="document.version_added")
    assert event.after["needs_reading"] is answer


@pytest.mark.django_db
@pytest.mark.parametrize("answer", [True, False])
def test_the_signed_facts_and_the_approval_carry_the_answer(document, lead, director, pdf, answer):
    version = add(lead, document, pdf, needs_reading=answer)
    assert services.signed_facts(document, version)["version"]["needs_reading"] is answer
    submit(lead, document, version)
    approve(director, document, version)
    sign_off = SignOff.objects.get()
    assert signoffs.signed(sign_off)["record"]["version"]["needs_reading"] is answer


@pytest.mark.django_db
def test_the_answer_is_part_of_what_is_signed(document, lead, pdf):
    yes = services.signed_facts(document, add(lead, document, pdf, needs_reading=True))
    version = Version.objects.get()
    version.needs_reading = False  # in memory only: what a page would show
    no = services.signed_facts(document, version)
    assert yes != no and yes["version"]["needs_reading"] is True


# ------------------------------------------------------------------------------ the form


def test_the_form_asks_the_question_with_yes_chosen_first():
    field = VersionForm().fields["needs_reading"]
    assert field.label == "Do people need to read this version?"
    assert [value for value, _ in field.choices] == ["yes", "no"]
    assert field.choices == READING_CHOICES
    assert field.initial == "yes"
    assert VersionForm().initial.get("needs_reading", "yes") == "yes"


@pytest.mark.django_db
def test_the_upload_page_shows_the_radios_with_yes_chosen(client, document, lead):
    client.force_login(lead)
    page = client.get(add_url(document))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Do people need to read this version?" in html
    assert chosen(html) == ["yes"]
    assert "Yes, people need to read it" in html and "No new reading needed" in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, True),
        ({"needs_reading": "yes"}, True),
        ({"needs_reading": "no"}, False),
        ({"needs_reading": ""}, True),
    ],
)
def test_the_upload_form_records_the_answer(client, document, lead, pdf, fields, expected):
    client.force_login(lead)
    answer = post_version(client, document, pdf, **fields)
    assert answer.status_code == 302, answer.content.decode()[:1500]
    assert Version.objects.get().needs_reading is expected
    assert (
        AuditEvent.objects.get(action="document.version_added").after["needs_reading"] is expected
    )


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["maybe", "YES", "true", "1", "on"])
def test_an_invalid_answer_is_a_field_error(client, document, lead, pdf, value):
    client.force_login(lead)
    answer = post_version(client, document, pdf, needs_reading=value)
    assert answer.status_code == 200
    assert "needs_reading" in answer.context["form"].errors
    assert not Version.objects.exists()


@pytest.mark.django_db
def test_a_form_redrawn_after_a_refusal_keeps_the_answer_and_chooses_yes_when_absent(
    client, document, lead, pdf
):
    client.force_login(lead)
    absent = post_version(client, document, pdf, change_summary="")
    assert absent.status_code == 200 and "change_summary" in absent.context["form"].errors
    assert chosen(absent.content.decode()) == ["yes"]
    no = post_version(client, document, pdf, change_summary="", needs_reading="no")
    assert no.status_code == 200
    assert chosen(no.content.decode()) == ["no"]
    yes = post_version(client, document, pdf, change_summary="", needs_reading="yes")
    assert chosen(yes.content.decode()) == ["yes"]
    assert not Version.objects.exists()


@pytest.mark.django_db
def test_a_form_that_is_stale_and_sent_without_the_question_is_drawn_with_yes_chosen(
    client, document, lead, pdf
):
    client.force_login(lead)
    stale = post_version(client, document, pdf, expected_revision=fresh(document).revision + 5)
    assert stale.status_code == 200
    assert chosen(stale.content.decode()) == ["yes"]
    assert not Version.objects.exists()


@pytest.mark.django_db
def test_only_a_manager_uploads(client, document, lead, tech, pdf):
    client.force_login(tech)
    assert post_version(client, document, pdf, needs_reading="no").status_code == 403
    assert not Version.objects.exists()


# ------------------------------------------------------------------------------ the pages


@pytest.mark.django_db
def test_the_approval_page_shows_the_reading_fact(client, document, lead, director, pdf):
    version = add(lead, document, pdf, needs_reading=False)
    submit(lead, document, version)
    client.force_login(director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    page = text_of(client.get(url))
    assert re.search(r"Reading\s*(<[^>]+>\s*)*No new reading needed", page), page[-1500:]
    assert YES not in page


@pytest.mark.django_db
def test_the_approval_page_for_a_version_people_need_to_read(client, document, lead, director, pdf):
    version = add(lead, document, pdf)
    submit(lead, document, version)
    client.force_login(director)
    page = text_of(client.get(reverse("documents:version-approve", args=[document.pk, version.pk])))
    assert re.search(r"Reading\s*(<[^>]+>\s*)*People need to read it", page)
    # Signing it through the page signs it with the answer.
    revision = fresh(document).revision
    done = client.post(
        reverse("documents:version-approve", args=[document.pk, version.pk]),
        {
            **signing_data(director, PASSWORD),
            **history_fields(director, "document", document.pk),
            "expected_revision": revision,
            "shown_digest": services.digest_shown(
                services.signed_facts(document, version), director
            ),
        },
    )
    assert done.status_code == 302
    sign_off = SignOff.objects.get()
    assert signoffs.signed(sign_off)["record"]["version"]["needs_reading"] is True


def panel(html, start, end):
    return html[html.index(f'id="{start}"') : html.index(f'id="{end}"')]


@pytest.mark.django_db
def test_the_document_page_shows_the_reading_of_the_version_in_effect_and_on_its_way(
    client, document, lead, director, pdf
):
    in_effect(lead, director, document, pdf)  # version 1: people need to read it
    second = add(lead, document, pdf, "2", needs_reading=False)
    client.force_login(lead)
    html = text_of(client.get(reverse("documents:detail", args=[document.pk])))
    assert YES in panel(html, "current-heading", "details-heading")
    assert NO not in panel(html, "current-heading", "details-heading")
    assert NO in panel(html, "on-way-heading", "versions-heading")
    assert YES not in panel(html, "on-way-heading", "versions-heading")
    assert second.needs_reading is False


@pytest.mark.django_db
def test_every_staff_role_sees_the_reading_of_the_version_in_effect(
    request, client, document, lead, director, pdf
):
    version = in_effect(lead, director, document, pdf)
    assert version.needs_reading is True
    for who in ("tech", "agent", "admin"):
        client.force_login(request.getfixturevalue(who))
        html = text_of(client.get(reverse("documents:detail", args=[document.pk])))
        assert YES in panel(html, "current-heading", "details-heading")


@pytest.mark.django_db
def test_the_history_names_the_answer_after_the_version(client, document, lead, director, pdf):
    in_effect(lead, director, document, pdf)
    add(lead, document, pdf, "2", needs_reading=False)
    client.force_login(lead)
    html = text_of(client.get(reverse("documents:detail", args=[document.pk])))
    history = html[html.index('id="history-heading"') :]
    assert "Version 1, people need to read it" in history
    assert "Version 2, no new reading needed" in history


@pytest.mark.django_db(transaction=True)
def test_a_version_uploaded_before_the_question_shows_not_recorded(
    client, document, lead, director, pdf
):
    version = in_effect(lead, director, document, pdf)
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE documents_version DISABLE TRIGGER document_version_reading")
        cursor.execute(
            "UPDATE documents_version SET needs_reading = NULL WHERE id = %s", [version.pk]
        )
        cursor.execute("ALTER TABLE documents_version ENABLE TRIGGER document_version_reading")
    assert fresh(version).needs_reading is None
    client.force_login(lead)
    html = text_of(client.get(reverse("documents:detail", args=[document.pk])))
    assert UNKNOWN in panel(html, "current-heading", "details-heading")
    assert YES not in panel(html, "current-heading", "details-heading")


# ------------------------------------------------------------------------------ the database


def raw_update(version, value):
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE documents_version SET needs_reading = %s WHERE id = %s", [value, version.pk]
        )


@pytest.mark.django_db
@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("value", [True, False, None])
def test_the_database_refuses_any_change_to_the_answer(document, lead, pdf, answer, value):
    version = add(lead, document, pdf, needs_reading=answer)
    if value is answer:
        raw_update(version, value)  # the same answer is no change
        assert fresh(version).needs_reading is answer
        return
    with pytest.raises(DatabaseError, match="cannot be changed"):
        with transaction.atomic():
            raw_update(version, value)
    with pytest.raises(DatabaseError, match="cannot be changed"):
        with transaction.atomic():
            Version.objects.filter(pk=version.pk).update(needs_reading=value)
    version = fresh(version)
    version.needs_reading = value
    with pytest.raises(DatabaseError, match="cannot be changed"):
        with transaction.atomic():
            version.save()
    assert fresh(version).needs_reading is answer


@pytest.mark.django_db
def test_other_changes_to_a_version_are_not_refused(document, lead, pdf):
    version = add(lead, document, pdf, needs_reading=False)
    submit(lead, document, version)
    assert fresh(version).state == "in_review" and fresh(version).needs_reading is False


@pytest.mark.django_db
def test_the_database_refuses_a_new_version_without_an_answer(document, lead, pdf):
    kwargs = {
        "document": document,
        "label": "9",
        "change_summary": "Raw.",
        "original_name": pdf.name,
        "extension": pdf.extension,
        "content_type": pdf.content_type,
        "size": pdf.size,
        "sha256": pdf.sha256,
        "created_by": lead,
    }
    with pytest.raises(DatabaseError, match="records whether people need to read it"):
        with transaction.atomic():
            Version.objects.create(needs_reading=None, **kwargs)
    assert not Version.objects.exists()
    # Adapted (round 1 resolution): an insert that leaves the answer out (a worker of the previous
    # release) takes the column's database default, yes.
    left_out = Version.objects.create(**kwargs)
    left_out.refresh_from_db()
    assert left_out.needs_reading is True


# ------------------------------------------------------------------------------ the migration


def migrate(*target):
    call_command("migrate", *target, verbosity=0, interactive=False, stdout=StringIO())


PREVIOUS = [("documents", "0002_review_periods")]


@pytest.mark.django_db(transaction=True)
def test_versions_from_before_the_question_keep_no_answer_and_new_ones_need_one(
    module_on, lead, team, pdf
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate(PREVIOUS).apps
        OldDocument = old.get_model("documents", "Document")
        OldVersion = old.get_model("documents", "Version")
        document = OldDocument.objects.create(
            number="SOP-EX-401",
            title="Example filing procedure",
            doc_type="procedure",
            owner_team_id=team.pk,
            created_by_id=lead.pk,
            revision=2,
        )
        before = OldVersion.objects.create(
            document=document,
            label="1.0",
            change_summary="First example issue.",
            original_name=pdf.name,
            size=pdf.size,
            extension=pdf.extension,
            content_type=pdf.content_type,
            sha256=pdf.sha256,
            created_by_id=lead.pk,
            state="withdrawn",
            withdrawn_by_id=lead.pk,
            withdrawn_at=timezone.now(),
            withdrawal_reason="Example.",
        )
        assert not hasattr(before, "needs_reading")
        MigrationExecutor(connection).migrate(latest)
        kept = Version.objects.get(pk=before.pk)
        assert kept.needs_reading is None
        assert kept.reading_label == UNKNOWN
        # Their answer cannot be set after the fact, and a new version needs one.
        with pytest.raises(DatabaseError, match="cannot be changed"):
            with transaction.atomic():
                Version.objects.filter(pk=before.pk).update(needs_reading=True)
        assert Version.objects.get(pk=before.pk).needs_reading is None
        document = Document_of(before)
        created = add(lead, document, pdf, "2")
        assert created.needs_reading is True
    finally:
        migrate()


def Document_of(version):  # noqa: N802 - reads as the model it returns
    return Version.objects.get(pk=version.pk).document


@pytest.mark.django_db(transaction=True)
def test_reversing_is_refused_while_any_version_has_an_answer(module_on, lead, team, pdf):
    try:
        document = new_document(lead, team)
        version = add(lead, document, pdf, needs_reading=False)
        with pytest.raises(DatabaseError, match="cannot be reversed"):
            migrate("documents", "0002")
        # The later signed-return migration has already reversed at this point.
        assert Version.objects.values_list("needs_reading", flat=True).get(pk=version.pk) is False
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_trigger WHERE tgname = 'document_version_reading'"
            )
            assert cursor.fetchone()[0] == 1
    finally:
        migrate()


@pytest.mark.django_db(transaction=True)
def test_reversing_and_applying_again_once_no_version_has_an_answer(module_on, lead, team):
    try:
        new_document(lead, team)  # a document with no version does not prevent it
        migrate("documents", "0002")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'documents_version' AND column_name = 'needs_reading'"
            )
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT count(*) FROM pg_trigger WHERE tgname = 'document_version_reading'"
            )
            assert cursor.fetchone()[0] == 0
    finally:
        migrate()
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_trigger WHERE tgname = 'document_version_reading'")
        assert cursor.fetchone()[0] == 1


@pytest.mark.django_db(transaction=True)
def test_reversing_is_allowed_over_versions_that_have_no_answer(module_on, lead, team, pdf):
    """Only a recorded answer would be lost: versions from before the question carry none."""
    try:
        document = new_document(lead, team)
        version = add(lead, document, pdf)
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE documents_version DISABLE TRIGGER document_version_reading")
            cursor.execute(
                "UPDATE documents_version SET needs_reading = NULL WHERE id = %s", [version.pk]
            )
            cursor.execute("ALTER TABLE documents_version ENABLE TRIGGER document_version_reading")
        migrate("documents", "0002")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_trigger WHERE tgname = 'document_version_reading'"
            )
            assert cursor.fetchone()[0] == 0
    finally:
        migrate()
    assert Version.objects.get().needs_reading is None


@pytest.mark.django_db
def test_only_the_version_added_event_carries_the_answer(document, lead, director, pdf):
    version = add(lead, document, pdf, needs_reading=False)
    submit(lead, document, version)
    approve(director, document, version)
    others = AuditEvent.objects.exclude(action="document.version_added")
    assert others.exists()
    for event in others:
        assert "needs_reading" not in (event.after or {})
        assert "needs_reading" not in (event.before or {})


@pytest.mark.django_db
def test_a_scheduled_version_keeps_its_answer_through_the_flow(document, lead, director, pdf):
    version = add(lead, document, pdf, needs_reading=False)
    submit(lead, document, version)
    approve(director, document, version)
    with at(timezone.localdate()):
        schedule(lead, document, version, timezone.localdate())
    assert fresh(version).needs_reading is False
