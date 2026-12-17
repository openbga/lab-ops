"""Exercise the previous release's HTTP forms on either side of documents migration 0003."""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Version
from tests.signing_helpers import history_fields, signing_data

from .conftest import PASSWORD
from .test_reading import add
from .test_reviews import fresh, new_document, review, schedule, submit
from .test_reviews_round1_resolution import browser, hidden

pytestmark = pytest.mark.django_db(transaction=True)
ROOT = Path(__file__).resolve().parents[2]

# Use the entire previous release so its forms, signing code and account checks run together.
# Its HTTP client submits the actual form with the fields it was shown.
OLD_REQUEST = """
import json, sys
import django
django.setup()
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import setup_test_environment
from accounts.models import User
from documents.models import Version
from documents.sample import text_pdf

assert connection.settings_dict["NAME"] == sys.argv[1]
assert "needs_reading" not in {f.name for f in Version._meta.fields}
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
settings.STORAGES["staticfiles"]={"BACKEND":"django.contrib.staticfiles.storage.StaticFilesStorage"}
setup_test_environment()
user, url, fields = json.loads(sys.stdin.read())
session = Client(raise_request_exception=False)
session.force_login(User.objects.get(pk=user))
opened = session.get(url)
assert opened.status_code == 200, opened.status_code
form = opened.context["form"]
data = {field.name: field.value() for field in form.hidden_fields()}
if fields is None:
    print(json.dumps(data))
else:
    data.update(fields)
    if "upload" in form.fields:
        data["upload"] = SimpleUploadedFile("example.pdf", text_pdf(["Example filing record"]))
    sent = session.post(url, data)
    error = str(sent.exc_info[1]).splitlines()[0] if sent.exc_info else ""
    print(json.dumps({"status": sent.status_code, "error": error}))
"""


BASE = "250ec8d5bff2a991a460ccfeb8e1fd899d953db0"


@pytest.fixture(scope="module")
def base_app():
    # Adopted (master list, round 1): a shallow clone, as continuous integration checks out,
    # does not hold the release before.
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{BASE}^{{commit}}"], cwd=ROOT, capture_output=True
    )
    if present.returncode != 0:
        pytest.skip(f"The release before ({BASE[:7]}) is not in this clone's history.")
    archive = subprocess.check_output(["git", "archive", BASE], cwd=ROOT)
    # Concurrent tests scan this checkout for assets. Keep the old release outside it.
    with TemporaryDirectory(prefix=".review-base-") as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            files.extractall(directory, filter="data")
        yield directory


@pytest.fixture
def old_request(base_app):
    db_name = connection.settings_dict["NAME"]
    assert db_name.startswith("test_")  # Adopted: any disposable test database
    url = urlsplit(os.environ["DATABASE_URL"])
    env = dict(
        os.environ,
        DATABASE_URL=urlunsplit(url._replace(path="/" + db_name)),
        DJANGO_SETTINGS_MODULE="config.settings",
        PYTHONPATH=str(ROOT),
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("TEST_DATABASE_NAME", None)

    def send(user, route, args, fields=None):
        result = subprocess.run(
            [sys.executable, "-c", OLD_REQUEST, db_name],
            cwd=base_app,
            env=env,
            input=json.dumps([user.pk, reverse("documents:" + route, args=args), fields]),
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr[-2000:]
        return json.loads(result.stdout.splitlines()[-1])

    return send


def test_previous_worker_still_accepts_an_upload_after_migration(
    old_request, module_on, lead, team
):
    document = new_document(lead, team)
    result = old_request(
        lead, "version-add", [document.pk], {"label": "1", "change_summary": "First issue."}
    )
    assert result["status"] == 302, result
    assert Version.objects.get(document=document).needs_reading is True


def test_an_approval_completed_during_release_overlap_covers_the_reading_answer(
    old_request, module_on, lead, director, team, pdf
):
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=False)
    submit(lead, document, version)
    result = old_request(
        director,
        "version-approve",
        [document.pk, version.pk],
        {"confirm_password": PASSWORD},
    )
    # Adapted (master list, round 1 resolution): the database refuses an approval of a version
    # that needs no new reading whose signed facts leave the answer out. The previous release
    # cannot show that refusal, so its request fails (500); nothing is saved, and the approval
    # succeeds on the new release.
    assert result["status"] < 500 or "signed with that answer" in result["error"], result
    version = fresh(version)
    if version.state == "approved":
        assert signoffs.intact(version.approval)
        record = signoffs.signed(version.approval)["record"]["version"]
        assert record.get("needs_reading", "absent") is False
    else:
        assert version.state == "in_review" and version.approval_id is None
        assert not SignOff.objects.filter(record_id=version.pk, meaning="approved").exists()


def test_previous_worker_approves_a_version_people_need_to_read_without_the_answer(
    old_request, module_on, lead, director, team, pdf
):
    """Neighbour of the case above: the default answer (yes) needs no confirmation, so the
    previous release still approves such a version (after a code rollback, every version it
    uploads); its signed facts leave the answer out."""
    document = new_document(lead, team)
    version = add(lead, document, pdf, needs_reading=True)
    submit(lead, document, version)
    result = old_request(
        director, "version-approve", [document.pk, version.pk], {"confirm_password": PASSWORD}
    )
    assert result["status"] == 302, result
    version = fresh(version)
    assert version.state == "approved" and signoffs.intact(version.approval)
    assert version.approval.version == 1 and not version.approval.factors
    assert services.decision_intact(version, version.approval)
    assert "needs_reading" not in signoffs.signed(version.approval)["record"]["version"]


def test_previous_worker_uploads_and_approves_after_migration(
    old_request, module_on, lead, director, team
):
    """After a code rollback the previous release keeps working: its upload is recorded as
    needing reading (the column's default) and it approves it."""
    document = new_document(lead, team)
    added = old_request(
        lead, "version-add", [document.pk], {"label": "1", "change_summary": "First issue."}
    )
    assert added["status"] == 302, added
    version = Version.objects.get(document=document)
    assert version.needs_reading is True
    args = [document.pk, version.pk]
    assert old_request(lead, "version-submit", args, {})["status"] == 302
    assert (
        old_request(director, "version-approve", args, {"confirm_password": PASSWORD})["status"]
        == 302
    )
    assert fresh(version).state == "approved"


def test_open_base_approval_is_refreshed_after_upgrade_then_signs_the_legacy_version(
    old_request, module_on, lead, director, team
):
    document = new_document(lead, team)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        apps = MigrationExecutor(connection).migrate([("documents", "0002_review_periods")]).apps
        result = old_request(
            lead, "version-add", [document.pk], {"label": "A", "change_summary": "First issue."}
        )
        assert result["status"] == 302, result
        pk = apps.get_model("documents", "Version").objects.get(document_id=document.pk).pk
        args = [document.pk, pk]
        assert old_request(lead, "version-submit", args, {})["status"] == 302
        old_fields = old_request(director, "version-approve", args)
    finally:
        MigrationExecutor(connection).migrate(latest)
    url = reverse("documents:version-approve", args=args)
    session = browser(director)
    refused = session.post(url, {**old_fields, "confirm_password": PASSWORD})
    assert services.SHOWN_CHANGED in refused.context["form"].non_field_errors()
    assert b"Not recorded: uploaded before this was asked" in refused.content
    version = Version.objects.get(pk=pk)
    assert version.approval_id is None and version.needs_reading is None
    result = session.post(
        url,
        {
            "shown_digest": hidden(refused, "shown_digest"),
            "expected_revision": hidden(refused, "expected_revision"),
            **signing_data(director, PASSWORD),
            **history_fields(director, "document", document.pk),
        },
    )
    assert result.status_code == 302
    approval = fresh(version).approval
    assert signoffs.intact(approval)
    assert signoffs.signed(approval)["record"]["version"]["needs_reading"] is None
    schedule(lead, document, version, services.laboratory_today())
    recorded = review(director, document, version)
    assert signoffs.intact(recorded.sign_off)
    event = AuditEvent.objects.get(action="document.version_added", object_id=str(document.pk))
    assert "needs_reading" not in event.after
    assert (
        b"Not recorded: uploaded before this was asked"
        in session.get(reverse("documents:detail", args=[document.pk])).content
    )


def test_an_upload_form_served_by_the_base_worker_records_yes_on_the_new_one(
    old_request, module_on, lead, team, pdf
):
    from .test_reading import post_version

    document = new_document(lead, team)
    fields = old_request(lead, "version-add", [document.pk])
    result = post_version(browser(lead), document, pdf, **fields)
    assert result.status_code == 302
    assert Version.objects.get(document=document).needs_reading is True
    event = AuditEvent.objects.get(action="document.version_added", object_id=str(document.pk))
    assert event.after["needs_reading"] is True


def test_real_pre_upgrade_approval_and_review_remain_in_the_master_list(
    old_request, module_on, lead, director, team
):
    import csv
    import io

    from core.models import SignOff
    from documents.models import Review

    document = new_document(lead, team)
    today = services.laboratory_today()
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        apps = MigrationExecutor(connection).migrate([("documents", "0002_review_periods")]).apps
        result = old_request(
            lead, "version-add", [document.pk], {"label": "1", "change_summary": "First issue."}
        )
        assert result["status"] == 302, result
        version = apps.get_model("documents", "Version").objects.get(document_id=document.pk)
        args = [document.pk, version.pk]
        assert old_request(lead, "version-submit", args, {})["status"] == 302
        assert (
            old_request(director, "version-approve", args, {"confirm_password": PASSWORD})["status"]
            == 302
        )
        assert (
            old_request(lead, "version-schedule", args, {"effective_from": today.isoformat()})[
                "status"
            ]
            == 302
        )
        assert (
            old_request(
                director,
                "version-review",
                args,
                {
                    "outcome": "no_change",
                    "note": "Example review.",
                    "confirm_password": PASSWORD,
                },
            )["status"]
            == 302
        )
        signed_before = list(SignOff.objects.order_by("pk").values())
        assert len(signed_before) == 2
    finally:
        MigrationExecutor(connection).migrate(latest)
    assert list(SignOff.objects.order_by("pk").values()) == signed_before
    stored = Version.objects.get(pk=version.pk)
    assert stored.needs_reading is None and signoffs.intact(stored.approval)
    assert "needs_reading" not in signoffs.signed(stored.approval)["record"]["version"]
    assert signoffs.intact(Review.objects.get(version=stored).sign_off)
    result = browser(lead).get(reverse("documents:master-list"))
    assert result.status_code == 200
    (row,) = list(csv.DictReader(io.StringIO(result.content.decode("utf-8-sig"))))
    assert row["Version in effect"] == "1"
    assert row["Approved by"] == director.username
    assert row["Approved on"] == row["Last review"] == today.isoformat()
    assert row["Last review outcome"] == "No change needed"
