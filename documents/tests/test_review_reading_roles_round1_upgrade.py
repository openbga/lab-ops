"""Reading-role migration, previous-release forms, and the synthetic demonstration."""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from accounts.models import User
from core import demo, signoffs
from core.models import AuditEvent
from documents import reading, services
from documents.models import Document, ReadingAssignment, ReadingRequest
from teams.services import add_member
from tests.test_review_controlled_documents import document_demo_commands  # noqa: F401

from .test_reading_requests import ack, assign, remove
from .test_reading_roles import assign_role
from .test_reading_roles_migration import AFTER, BEFORE, leaves, migrate  # noqa: F401
from .test_reviews import approve, fresh, in_effect, new_document, schedule, submit, upload

BASE = "fe7e4f2ec7915dd59bd6600994377ebd47844c5d"

# The child process imports the base commit's complete application, connects to the test's own
# PostgreSQL database, opens the form and submits the hidden values it was actually shown.
BASE_FORM = """
import json, sys
from pathlib import Path

import django
django.setup()

from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import Client
from django.test.utils import setup_test_environment
from accounts.models import User
from documents.models import ReadingAssignment

database, actor, url, fields = json.load(sys.stdin)
assert database == connection.settings_dict["NAME"]
assert Path(apps.get_app_config("documents").path).parent == Path.cwd()
assert "role" not in {field.name for field in ReadingAssignment._meta.fields}
settings.STORAGES["staticfiles"] = {
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
}
setup_test_environment()
client = Client()
client.force_login(User.objects.get(pk=actor))
page = client.get(url)
assert page.status_code == 200, (url, page.status_code)
key = "member_form" if url.startswith("/teams/") else "form"
form = page.context[key]
assert set(fields) <= form.fields.keys()
data = {f.name: f.value() for f in form.hidden_fields() if f.value() is not None}
result = client.post(url, {**data, **fields})
errors = result.context[key].errors if result.context else None
assert result.status_code == 302, (result.status_code, url, errors)
"""


@pytest.fixture(scope="module")
def base_source(tmp_path_factory):
    # Adopted: the base commit is absent from a shallow clone (as in CI); skip there.
    root = Path(__file__).resolve().parents[2]
    present = subprocess.run(
        ["git", "cat-file", "-e", f"{BASE}^{{commit}}"], cwd=root, capture_output=True
    )
    if present.returncode != 0:
        pytest.skip("The base commit is not in this clone (a shallow checkout).")
    archive = subprocess.check_output(["git", "archive", BASE], cwd=root)
    path = tmp_path_factory.mktemp("reading_role_base")
    with tarfile.open(fileobj=io.BytesIO(archive)) as checkout:
        checkout.extractall(path, filter="data")
    return path


@pytest.fixture
def base_post(base_source):
    database = connection.settings_dict["NAME"]
    assert database.startswith("test_")
    url = urlsplit(os.environ["DATABASE_URL"])._replace(path="/" + database)
    env = {
        **os.environ,
        "DATABASE_URL": url.geturl(),
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "PYTHONPATH": "",
    }
    env.pop("TEST_DATABASE_NAME", None)

    def post(actor, route, args, **fields):
        page = reverse(route, args=args)
        result = subprocess.run(
            [sys.executable, "-c", BASE_FORM],
            input=json.dumps([database, actor.pk, page, fields]),
            cwd=base_source,
            env=env,
            text=True,
            capture_output=True,
            timeout=45,
        )
        assert result.returncode == 0, result.stderr

    return post


@pytest.mark.django_db(transaction=True)
def test_previous_release_posts_its_team_and_person_forms_on_schema_0005(
    module_on, lead, director, tech, agent, team, pdf, base_post
):
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf)
    add_member(actor=lead, team=team, user=tech)
    revision = fresh(document).revision
    for target, reader in (({"team": team.pk}, tech), ({"person": agent.pk}, agent)):
        base_post(lead, "documents:reading-assign", [document.pk], **target)
        assignment = ReadingAssignment.objects.get(document=document, removed_at=None)
        assert assignment.role == ""
        assert assignment.team_id == target.get("team")
        assert assignment.person_id == target.get("person")
        request = ReadingRequest.objects.get(person=reader, version=version)
        assert request.asked_on == version.effective_from
        base_post(
            lead, "documents:reading-remove", [document.pk, assignment.pk], reason="New duties."
        )
        assignment.refresh_from_db()
        assert assignment.removed_by_id == lead.pk and assignment.removal_reason == "New duties."
        assert ReadingRequest.objects.filter(pk=request.pk, person=reader).exists()
        assert (
            AuditEvent.objects.get(
                object_id=str(document.pk),
                action="document.reading_unassigned",
                before__assignment=assignment.pk,
            ).reason
            == "New duties."
        )
    assert fresh(document).revision == revision + 4
    assert set(ReadingRequest.objects.values_list("person_id", flat=True)) == {tech.pk, agent.pk}


@pytest.mark.django_db(transaction=True)
def test_previous_release_scheduling_and_team_join_match_the_documented_upgrade_limit(
    module_on, lead, director, tech, agent, team, pdf, base_post
):
    """The upgrade guidance must agree with the previous worker on team and named readers."""
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approve(director, document, version)
    assign(lead, document, team=team)
    assign(lead, document, person=lead)
    assign_role(lead, document, "technical")
    add_member(actor=lead, team=team, user=agent)
    base_post(
        lead,
        "documents:version-schedule",
        [document.pk, version.pk],
        effective_from=services.laboratory_today().isoformat(),
    )
    asked = ReadingRequest.objects.filter(version=version).order_by("person__username")
    scheduled = list(asked.values_list("person__username", flat=True))
    assert scheduled == [agent.username, lead.username]
    base_post(lead, "teams:team-detail", [team.pk], user=tech.pk)
    assert fresh(version).effective_from == services.laboratory_today()
    assert team.memberships.filter(user=tech).exists()
    after_join = list(asked.values_list("person__username", flat=True))
    assert after_join == [agent.username, lead.username, tech.username]

    # Check the obsolete statements against the observed behavior. A deployer can correct the
    # descriptions without choosing any particular replacement wording.
    obsolete = {
        "docs/product.md": (
            "a version given its effective date, a member added to a team or a role given by "
            "the previous release asks nobody,"
        ),
        "docs/architecture.md": (
            "a version given its effective date, a member added to a team or a role given by a "
            "worker of the previous release asks nobody (that release has no `_on_roles_given`)"
        ),
        "docs/pages/documents/detail.json": (
            "an effective date set, a member added to a team or a role given by the previous "
            "release asks nobody to read,"
        ),
        "docs/pages/documents/version-schedule.json": (
            "an effective date set by the previous release asks nobody to read the version."
        ),
    }
    root = Path(__file__).resolve().parents[2]
    inaccurate = [
        name
        for name, statement in obsolete.items()
        if statement in " ".join((root / name).read_text().split())
    ]
    assert not inaccurate, (
        f"Previous release asked {scheduled} at scheduling and {tech.username!r} at team join. "
        f"The 'asks nobody' claim remains in {', '.join(inaccurate)}."
    )


def standing_records(document):
    return {
        "requests": list(ReadingRequest.objects.filter(version__document=document).values()),
        "audit": list(
            AuditEvent.objects.filter(object_type="documents.document", object_id=str(document.pk))
            .order_by("pk")
            .values()
        ),
    }


@pytest.mark.django_db(transaction=True)
def test_removed_and_signed_person_history_survives_a_migration_round_trip(
    leaves,  # noqa: F811
    module_on,
    lead,
    director,
    tech,
    team,
    pdf,
):
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf)
    assignment, _ = assign(lead, document, person=tech)
    ack(tech, document, version)
    remove(lead, document, assignment, "Moved to another bench.")
    before = standing_records(document)
    try:
        migrate(BEFORE)
        assert standing_records(document) == before
    finally:
        migrate(AFTER)
    restored = fresh(assignment)
    assert restored.role == "" and restored.removal_reason == "Moved to another bench."
    assert standing_records(document) == before
    signed = ReadingRequest.objects.get(version=version, person=tech)
    assert signoffs.intact(signed.sign_off)
    assert signed.acknowledged_at == signed.sign_off.signed_at


@pytest.mark.django_db(transaction=True)
def test_reassigned_role_history_retains_guards_after_refused_reverse(
    leaves,  # noqa: F811
    module_on,
    lead,
    team,
):
    document = new_document(lead, team)
    first, _ = assign_role(lead, document, "technical")
    remove(lead, document, first)
    second, _ = assign_role(lead, document, "technical")
    other = new_document(lead, team, number="SOP-CHEM-903")
    assign_role(lead, other, "technical")
    with pytest.raises(DatabaseError, match="0005 cannot be reversed"):
        migrate(BEFORE)
    assert AFTER in MigrationExecutor(connection).loader.applied_migrations
    table = ReadingAssignment._meta.db_table
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET role = 'admin' WHERE id = %s", [first.pk])
    with pytest.raises(IntegrityError, match="document_reading_role_once"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} (document_id, role, added_by_id, added_at, removal_reason)"
                " VALUES (%s, 'technical', %s, now(), '')",
                [document.pk, lead.pk],
            )
    assert fresh(first).role == "technical"
    assert reading.active_assignments(document).get() == second
    assert reading.active_assignments(other).get().role == "technical"


@pytest.mark.django_db
def test_demo_manual_asks_its_seeded_role_when_first_released(document_demo_commands):  # noqa: F811
    assert demo.nonempty_tables() == []
    document_demo_commands("seed_demo")
    document = Document.objects.get(number="EXT-ANA-002")
    draft = document.versions.get()
    role = reading.active_assignments(document).get()
    assert (role.role, role.team_id, role.person_id) == ("technical", None, None)
    assert not ReadingRequest.objects.filter(version=draft).exists()
    manager = User.objects.get(username="demo_supervisor")
    approver = User.objects.get(username="demo_technical")
    submit(manager, document, draft)
    approve(approver, document, draft)
    day = services.laboratory_today()
    schedule(manager, document, draft, day)
    # This manual names a laboratory. Role holders with no team there do not receive it.
    assert document.laboratory_id is not None
    technical = User.objects.filter(client=None, groups__name="technical")
    holders = set(
        technical.filter(team_memberships__team__laboratory_id=document.laboratory_id).values_list(
            "pk", flat=True
        )
    )
    assert approver.pk in holders
    assert technical.exclude(pk__in=holders).exists()
    assert (
        set(
            ReadingRequest.objects.filter(version=draft, asked_on=day).values_list(
                "person_id", flat=True
            )
        )
        == holders
    )
