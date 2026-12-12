"""Read-acknowledgement upgrade and demo checks on a disposable PostgreSQL database."""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core import demo, signoffs
from core.models import AuditEvent, SignOff
from documents import reading, services
from documents.models import (
    Document,
    ReadingAssignment,
    ReadingRequest,
    Review,
    Version,
    VersionFile,
)
from teams.models import TeamMembership
from teams.services import add_member
from tests.test_review_controlled_documents import document_demo_commands  # noqa: F401

from .conftest import PASSWORD
from .test_reading_requests import assign
from .test_reviews import approve, fresh, in_effect, new_document, submit, upload

BASE = "1064499dbf153beb14a62163404db7a930c82abe"
BEFORE = ("documents", "0003_version_needs_reading")
AFTER = ("documents", "0004_reading")


def restore_latest():
    """Adapted (reading roles): every app back at its latest migration, documents 0005 included,
    so the services of this release run on its schema after a test that went back."""
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())


READING_TABLES = {"documents_readingassignment", "documents_readingrequest"}

# The child imports the full base commit, opens its own GET form and posts its hidden and
# visible fields on its own session, using only the current pytest database.
OLD_FORM = """
import json, sys
from pathlib import Path
import django
from django.conf import settings

django.setup()
from django.apps import apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from django.test.utils import setup_test_environment
from accounts.models import User
from documents.sample import text_pdf

database, actor, url, fields = json.load(sys.stdin)
assert database == connection.settings_dict["NAME"]
assert Path(apps.get_app_config("documents").path).parent == Path.cwd()
assert "readingrequest" not in apps.get_app_config("documents").models
settings.STORAGES["staticfiles"] = {
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
}
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
setup_test_environment()
client = Client()
client.force_login(User.objects.get(pk=actor))
page = client.get(url)
assert page.status_code == 200, (page.status_code, url)
form_key = "member_form" if url.startswith("/teams/") else "form"
form = page.context[form_key]
assert set(fields) <= form.fields.keys()
data = {field.name: field.value() for field in form.hidden_fields() if field.value() is not None}
data.update(fields)
if "upload" in form.fields:
    data["upload"] = SimpleUploadedFile("example.pdf", text_pdf(["Synthetic work instruction"]))
result = client.post(url, data)
errors = result.context[form_key].errors if result.context and form_key in result.context else None
assert result.status_code == 302, (result.status_code, url, errors)
"""


@pytest.fixture(scope="module")
def previous_release(tmp_path_factory):
    # Adopted: the base commit is absent from a shallow clone (as in CI); skip there.
    root = Path(__file__).resolve().parents[2]
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{BASE}^{{commit}}"], cwd=root, capture_output=True
    )
    if present.returncode != 0:
        pytest.skip("The base commit is not in this clone (a shallow checkout).")
    source = tmp_path_factory.mktemp("reading_base")
    archive = subprocess.check_output(
        ["git", "archive", BASE], cwd=Path(__file__).resolve().parents[2]
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(source, filter="data")
    return source


@pytest.fixture
def old_post(previous_release):
    database = connection.settings_dict["NAME"]
    assert database.startswith("test_")  # Adapted: any disposable test database
    url = urlsplit(os.environ["DATABASE_URL"])._replace(path="/" + database)
    env = {
        **os.environ,
        "DATABASE_URL": url.geturl(),
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "PYTHONPATH": "",
    }
    env.pop("TEST_DATABASE_NAME", None)

    def submit_form(actor, route, args, **fields):
        result = subprocess.run(
            [sys.executable, "-c", OLD_FORM],
            cwd=previous_release,
            env=env,
            input=json.dumps([database, actor.pk, reverse(route, args=args), fields]),
            text=True,
            capture_output=True,
            timeout=40,
        )
        assert result.returncode == 0, result.stderr

    return submit_form


def previous_rows():
    return {
        model._meta.label: list(
            model.objects.order_by("pk").values(
                *(
                    field.attname
                    for field in model._meta.concrete_fields
                    if field.name not in ("rejection", "laboratory")
                )
            )
        )
        for model in (Document, Version, VersionFile, Review, SignOff, AuditEvent)
    }


@pytest.mark.django_db(transaction=True)
def test_base_signed_records_survive_forward_reverse_and_reapplication(
    old_post, module_on, lead, director, tech, team
):
    today = services.laboratory_today()
    try:
        before = MigrationExecutor(connection).migrate([BEFORE]).apps
        assert READING_TABLES.isdisjoint(connection.introspection.table_names())
        document = before.get_model("documents", "Document").objects.create(
            number="SOP-EX-001",
            title="Example document",
            doc_type="procedure",
            owner_team_id=team.pk,
            created_by_id=lead.pk,
        )
        old_post(
            lead, "documents:version-add", [document.pk], label="1", change_summary="First issue."
        )
        version = Version.objects.only("pk").get(document_id=document.pk)
        args = [document.pk, version.pk]
        old_post(lead, "documents:version-submit", args)
        old_post(director, "documents:version-approve", args, confirm_password=PASSWORD)
        old_post(lead, "documents:version-schedule", args, effective_from=today.isoformat())
        old_post(
            director,
            "documents:version-review",
            args,
            confirm_password=PASSWORD,
            outcome="no_change",
            note="Synthetic review.",
        )
        snapshot = previous_rows()
        assert SignOff.objects.count() == 2
        for target in (AFTER, BEFORE, AFTER):
            MigrationExecutor(connection).migrate([target])
            assert previous_rows() == snapshot
            assert all(signoffs.intact(sign) for sign in SignOff.objects.all())
            tables = set(connection.introspection.table_names())
            if target == AFTER:
                assert READING_TABLES <= tables
                assert (
                    not ReadingAssignment.objects.exists() and not ReadingRequest.objects.exists()
                )
            else:
                assert READING_TABLES.isdisjoint(tables)
    finally:
        restore_latest()
    assign(lead, Document.objects.get(pk=document.pk), person=tech)
    assert ReadingRequest.objects.get(person=tech, version=version).asked_on == today


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("history", ["active", "removed", "request_only"])
def test_reversal_refused_without_erasing_or_unrecording_history(
    history, module_on, lead, director, tech, team, pdf
):
    document = new_document(lead, team)
    if history == "request_only":
        version = in_effect(lead, director, document, pdf)
        ReadingRequest.objects.create(version=version, person=tech, asked_on=version.effective_from)
    else:
        assignment, _ = assign(lead, document, person=tech)
        if history == "removed":
            reading.remove_assignment(
                actor=lead,
                document=document,
                expected_revision=fresh(document).revision,
                assignment_id=assignment.pk,
                reason="Synthetic reassignment.",
            )
    # Adapted (reading roles): the columns migration 0004 made. Going back reverses 0005 first,
    # which this history allows (no assignment names a role), so the role column is gone when
    # 0004 refuses.
    columns = [
        "id",
        "document_id",
        "person_id",
        "team_id",
        "added_by_id",
        "added_at",
        "removed_by_id",
        "removed_at",
        "removal_reason",
    ]
    assignments = list(ReadingAssignment.objects.values(*columns))
    requests = list(ReadingRequest.objects.values())
    try:
        with pytest.raises(DatabaseError, match="0004 cannot be reversed"):
            MigrationExecutor(connection).migrate([BEFORE])
        assert AFTER in MigrationExecutor(connection).loader.applied_migrations
        assert list(ReadingAssignment.objects.values(*columns)) == assignments
        assert list(ReadingRequest.objects.values()) == requests
    finally:
        restore_latest()


@pytest.mark.django_db(transaction=True)
def test_previous_worker_posts_schedule_and_team_forms_while_new_workers_ask(
    old_post, module_on, lead, director, agent, tech, team, pdf
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approve(director, document, version)
    add_member(actor=lead, team=team, user=tech)
    assign(lead, document, team=team)
    today = services.laboratory_today()
    old_post(
        lead,
        "documents:version-schedule",
        [document.pk, version.pk],
        effective_from=today.isoformat(),
    )
    assert fresh(version).effective_from == today
    old_post(lead, "teams:team-detail", [team.pk], user=agent.pk)
    assert TeamMembership.objects.filter(team=team, user=agent).exists()
    assert not ReadingRequest.objects.exists()
    assert not AuditEvent.objects.filter(action="document.reading_asked").exists()
    add_member(actor=lead, team=team, user=director)
    assert set(ReadingRequest.objects.values_list("person_id", flat=True)) == {director.pk}
    assign(lead, document, person=lead)
    expected = {agent.pk, tech.pk, director.pk, lead.pk}
    assert (
        set(
            ReadingRequest.objects.filter(version=version, asked_on=today).values_list(
                "person_id", flat=True
            )
        )
        == expected
    )


@pytest.fixture
def seeded(document_demo_commands):  # noqa: F811
    assert demo.nonempty_tables() == []
    document_demo_commands("seed_demo", announce_accounts=True)
    return services.laboratory_today()


@pytest.mark.django_db
def test_fresh_demo_creates_the_assigned_teams_waiting_readers_and_preserved_history(seeded):
    expected = {
        ("SOP-CHEM-012", "technical"),
        ("SOP-MIC-003", "technical"),
        ("FRM-SR-004", "accessioning"),
        ("POL-PRIV-001", "client-services"),
        ("POL-PRIV-001", "quality"),
    }
    # Adapted (reading roles): the seed also assigns the analyser manual to Technical staff.
    teams = ReadingAssignment.objects.filter(team__isnull=False)
    assert set(teams.values_list("document__number", "team__slug")) == expected
    assert set(
        ReadingAssignment.objects.filter(team__isnull=True).values_list("document__number", "role")
    ) == {("EXT-ANA-002", "technical")}
    assert Document.objects.count() == 6
    instruction = Document.objects.get(number="CLI-DESK-001")
    assert not ReadingAssignment.objects.filter(document=instruction).exists()
    for version in Version.objects.filter(effective_from__isnull=False):
        if version.document_id == instruction.pk:
            assert not ReadingRequest.objects.filter(version=version).exists()
            continue
        people = reading.assigned_people(version.document)
        requests = ReadingRequest.objects.filter(version=version)
        assert set(requests.values_list("person_id", flat=True)) == people
        assert {request.asked_on for request in requests} == {version.effective_from}
        for request in requests.exclude(sign_off=None):
            assert signoffs.intact(request.sign_off)
            assert request.person_id == request.sign_off.signed_by_id
            assert request.acknowledged_at == request.sign_off.signed_at
    assert not ReadingRequest.objects.filter(version__effective_from=None).exists()
    privacy = Document.objects.get(number="POL-PRIV-001")
    for version, expected in (
        (
            "1",
            {
                "demo_account_manager": reading.LAPSED_STATUS,
                "demo_client_services": reading.ACKNOWLEDGED_STATUS,
            },
        ),
        ("2", {"demo_account_manager": reading.WAITING, "demo_client_services": reading.WAITING}),
    ):
        rows = reading.version_requests(privacy.versions.get(label=version), seeded)
        assert expected.items() <= {row.person.username: row.status for row in rows}.items()
    culture = Version.objects.get(document__number="SOP-MIC-003")
    assert {row.status for row in reading.version_requests(culture, seeded)} == {
        reading.LAPSED_STATUS
    }


@pytest.mark.django_db
def test_fresh_demo_has_an_acknowledgement_for_each_assigned_version_given_a_date(seeded):
    """Adapted (round 1 resolution): the architecture guide now says the demonstration has some
    people acknowledge versions in effect, leaving the retired procedure's request lapsed. Every
    assigned version that took effect and is not retired has an acknowledgement."""
    from django.db.models import Q

    from documents import services

    today = services.laboratory_today()
    versions = Version.objects.filter(
        Q(retired_on__isnull=True) | Q(retired_on__gt=today),
        document__reading_assignments__isnull=False,
        effective_from__lte=today,
    )
    missing = list(
        versions.exclude(reading_requests__sign_off__isnull=False)
        .order_by("document__number", "label")
        .values_list("document__number", "label")
        .distinct()
    )
    assert missing == []
