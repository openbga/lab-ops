"""Ordinary upload, approval, scheduling and review requests during a rolling upgrade."""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.conf import settings
from django.db import connection
from django.urls import reverse

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Review, Version
from tests.signing_helpers import history_fields, signing_data

from .conftest import PASSWORD
from .test_reading import add
from .test_review_master_list_round1_upgrade import base_app as base_app
from .test_review_master_list_round1_upgrade import old_request as old_request
from .test_reviews import fresh, new_document, submit
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db(transaction=True)
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("reading", [True, False], ids=["old-upload-yes", "new-upload-no"])
def test_mixed_release_journey_keeps_the_accepted_signature_and_review(
    old_request, module_on, lead, director, team, pdf, reading
):
    document = new_document(lead, team)
    if reading:
        result = old_request(
            lead, "version-add", [document.pk], {"label": "A", "change_summary": "First issue."}
        )
        assert result["status"] == 302, result
        version = Version.objects.get(document=document)
    else:
        version = add(lead, document, pdf, label="A", needs_reading=False)
    assert version.needs_reading is reading
    args = [document.pk, version.pk]
    assert old_request(lead, "version-submit", args, {})["status"] == 302
    revision = fresh(document).revision
    accepted = old_request(director, "version-approve", args, {"confirm_password": PASSWORD})
    approvals = SignOff.objects.filter(
        record_type="documents.version", record_id=version.pk, meaning="approved"
    )
    approval_events = AuditEvent.objects.filter(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_approved",
    )
    if reading:
        assert accepted["status"] == 302, accepted
        assert "needs_reading" not in signoffs.signed(approvals.get())["record"]["version"]
    else:
        assert accepted["status"] == 500 and "signed with that answer" in accepted["error"]
        assert fresh(document).revision == revision
        assert fresh(version).state == "in_review" and fresh(version).approval_id is None
        assert not approvals.exists() and not approval_events.exists()
        session = browser(director)
        url = reverse("documents:version-approve", args=args)
        opened = session.get(url)
        assert b"No new reading needed" in opened.content
        retry = session.post(
            url,
            {
                "expected_revision": hidden(opened, "expected_revision"),
                "shown_digest": hidden(opened, "shown_digest"),
                **signing_data(director, PASSWORD),
                **history_fields(director, "document", document.pk),
            },
        )
        assert retry.status_code == 302
        assert signoffs.signed(approvals.get())["record"]["version"]["needs_reading"] is False
    approval = approvals.get()
    assert signoffs.intact(approval)
    assert approval_events.get().after["sign_off"] == approval.pk

    today = services.laboratory_today()
    assert (
        old_request(lead, "version-schedule", args, {"effective_from": today.isoformat()})["status"]
        == 302
    )
    assert (
        old_request(
            director,
            "version-review",
            args,
            {
                "outcome": "no_change",
                "note": "Reviewed the synthetic filing example.",
                "confirm_password": PASSWORD,
            },
        )["status"]
        == 302
    )
    kept = fresh(version)
    assert kept.needs_reading is reading and kept.approval_id == approval.pk
    assert kept.effective_from == today
    reviewed = Review.objects.get(version=version)
    assert reviewed.outcome == "no_change" and signoffs.intact(reviewed.sign_off)


@pytest.mark.xfail(
    strict=True,
    reason="Documented limit (round 2 resolution, docs/architecture.md Version.needs_reading): "
    "the previous release does not read the answer and the column's default, yes, applies; it "
    "fails towards asking people to read, this release's page shows the answer recorded, and "
    "the upload help asks the supervisor to check it after the upgrade and upload again.",
)
def test_a_no_chosen_on_the_new_upload_form_survives_a_post_to_an_older_worker(
    base_app, module_on, lead, team
):
    document = new_document(lead, team)
    uploader = browser(lead)
    url = reverse("documents:version-add", args=[document.pk])
    form = uploader.get(url).context["form"]
    choices = dict(form.fields["needs_reading"].choices)
    no = next(value for value, label in choices.items() if label == "No new reading needed")
    data = {
        "label": form["label"].value(),
        "expected_revision": form["expected_revision"].value(),
        "change_summary": "Corrected spelling. No change in the work.",
        "needs_reading": no,
    }
    # The same signed-in browser posts the fields of the page it opened, to the same URL.
    # Only the release serving the POST changes.
    old_post = """
import json, sys
import django
django.setup()
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import setup_test_environment
from documents.models import Version
from documents.sample import text_pdf

name, cookie, url, data = json.load(sys.stdin)
assert connection.settings_dict["NAME"] == name
assert not any(f.name == "needs_reading" for f in Version._meta.fields)
settings.ALLOWED_HOSTS = ["testserver"]
settings.STORAGES["staticfiles"]={"BACKEND":"django.contrib.staticfiles.storage.StaticFilesStorage"}
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
setup_test_environment()
client = Client(raise_request_exception=False)
client.cookies[settings.SESSION_COOKIE_NAME] = cookie
data["upload"] = SimpleUploadedFile("filing.pdf", text_pdf(["Synthetic filing record"]))
result = client.post(url, data)
form = result.context["form"] if result.context and "form" in result.context else None
has_form_errors = bool(form is not None and form.errors)
print(json.dumps([result.status_code, result.get("Location"), has_form_errors]))
"""
    name = connection.settings_dict["NAME"]
    assert name.startswith("test_")
    url_parts = urlsplit(os.environ["DATABASE_URL"])
    env = dict(
        os.environ,
        DJANGO_SETTINGS_MODULE="config.settings",
        PYTHONPATH=str(ROOT),
        PYTHONDONTWRITEBYTECODE="1",
        DATABASE_URL=urlunsplit(url_parts._replace(path="/" + name)),
    )
    env.pop("TEST_DATABASE_NAME", None)
    cookie = uploader.cookies[settings.SESSION_COOKIE_NAME].value
    worker = subprocess.run(
        [sys.executable, "-c", old_post],
        cwd=base_app,
        env=env,
        capture_output=True,
        text=True,
        input=json.dumps([name, cookie, url, data]),
        timeout=30,
    )
    assert worker.returncode == 0, worker.stderr[-2000:]
    status, target, form_errors = json.loads(worker.stdout.splitlines()[-1])
    if status == 302 and target == reverse("documents:detail", args=[document.pk]):
        saved = Version.objects.get(document=document)
        assert saved.needs_reading is False, "Selected No; the successful upload stored Yes"
    else:
        # An explicit refusal prevents an incorrect, immutable draft being recorded.
        assert (status == 200 and form_errors) or status in {400, 409, 422}, (status, target)
        assert not Version.objects.filter(document=document).exists()
        assert not AuditEvent.objects.filter(
            object_id=str(document.pk), action="document.version_added"
        ).exists()


def test_post_migration_uploads_include_the_default_in_the_event_and_visible_history(
    old_request, module_on, lead, team
):
    document = new_document(lead, team)
    result = old_request(
        lead, "version-add", [document.pk], {"label": "A", "change_summary": "First issue."}
    )
    assert result["status"] == 302
    version = Version.objects.get(document=document)
    assert version.needs_reading is True
    session = browser(lead)
    detail = session.get(reverse("documents:detail", args=[document.pk]))
    assert detail.context["on_way"].reading_label == "People need to read it"
    event = AuditEvent.objects.get(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_added",
    )
    (line,) = [
        row["detail"] for row in detail.context["history"] if row["title"] == "Version uploaded"
    ]
    # Adapted (round 2 resolution): the event is the previous release's and stays as it wrote it,
    # without the answer (docs/architecture.md, Version.needs_reading); the history names the
    # version's recorded answer, set when the row was inserted and never changed.
    assert "needs_reading" not in event.after
    assert line == "Version A, people need to read it"


@pytest.mark.parametrize("reading", [True, False])
def test_the_previous_worker_can_withdraw_a_new_draft_with_either_answer(
    old_request, module_on, lead, team, pdf, reading
):
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=reading)
    result = old_request(
        lead, "version-withdraw", [document.pk, version.pk], {"reason": "Superseded example draft."}
    )
    assert result["status"] == 302, result
    kept = fresh(version)
    assert kept.state == "withdrawn" and kept.needs_reading is reading


def test_published_descriptions_of_what_an_existing_approval_signed(
    old_request, module_on, lead, director, team
):
    document = new_document(lead, team)
    assert (
        old_request(
            lead, "version-add", [document.pk], {"label": "A", "change_summary": "First issue."}
        )["status"]
        == 302
    )
    version = Version.objects.get(document=document)
    args = [document.pk, version.pk]
    assert old_request(lead, "version-submit", args, {})["status"] == 302
    assert (
        old_request(director, "version-approve", args, {"confirm_password": PASSWORD})["status"]
        == 302
    )
    version.refresh_from_db()
    assert version.needs_reading is True and signoffs.intact(version.approval)
    assert "needs_reading" not in signoffs.signed(version.approval)["record"]["version"]

    # These are the two published statements contradicted by this existing approval.
    # The check is against the inaccurate sentences, without prescribing replacement wording.
    notes = (ROOT / "changelog.d/2026-12-08-document-master-list.md").read_text()
    detail = json.loads((ROOT / "docs/pages/documents/detail.json").read_text())
    current = next(s for s in detail["sections"] if s["title"] == "Version in effect")
    help_text = next(i["description"] for i in current["items"] if i["label"] == "Reading")
    claims = [
        ("Technical notes", notes, "any change to it, and an approval not signed with it."),
        (
            "Reading help",
            help_text,
            "recorded once by the supervisor who uploaded it and signed with its approval:",
        ),
    ]
    inaccurate = [name for name, text, overclaim in claims if overclaim in text]
    assert not inaccurate, (
        f"Accepted Yes approval omits reading, contrary to {', '.join(inaccurate)}"
    )


@pytest.mark.parametrize("reading", [True, False], ids=["yes", "no"])
@pytest.mark.parametrize("opened_on_old", [True, False], ids=["old-to-new", "new-to-old"])
def test_cross_release_approval_form_requires_the_reader_to_check_the_changed_facts(
    old_request, module_on, lead, director, team, pdf, reading, opened_on_old
):
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=reading)
    submit(lead, document, version)
    revision = fresh(document).revision
    args = [document.pk, version.pk]
    url = reverse("documents:version-approve", args=args)
    session = browser(director)
    if opened_on_old:
        shown = old_request(director, "version-approve", args)
        refused = session.post(url, {**shown, "confirm_password": PASSWORD})
        assert refused.status_code == 200
        assert services.SHOWN_CHANGED in refused.context["form"].non_field_errors()
    else:
        form = session.get(url).context["form"]
        shown = {field.name: field.value() for field in form.hidden_fields()}
        refused = old_request(
            director, "version-approve", args, {**shown, "confirm_password": PASSWORD}
        )
        assert refused["status"] == 200, refused
    assert fresh(document).revision == revision
    assert fresh(version).state == "in_review" and fresh(version).approval_id is None
    assert not SignOff.objects.filter(
        record_type="documents.version", record_id=version.pk
    ).exists()
    assert not AuditEvent.objects.filter(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_approved",
    ).exists()

    form = session.get(url).context["form"]
    checked = {field.name: field.value() for field in form.hidden_fields()}
    assert (
        session.post(
            url,
            {
                **checked,
                **signing_data(director, PASSWORD),
                **history_fields(director, "document", document.pk),
            },
        ).status_code
        == 302
    )
    signed = fresh(version).approval
    assert (
        signoffs.intact(signed)
        and signoffs.signed(signed)["record"]["version"]["needs_reading"] is reading
    )
