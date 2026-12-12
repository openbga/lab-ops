"""Migration documents 0005 (reading assignments to a laboratory role) on a disposable PostgreSQL
database: assignments made before it are kept, the database refuses what it should (changing a
role, an assignment naming two targets, an unknown role or none), a row written the way the
previous release writes it, and reversal. Raw SQL after rolling back, never today's model."""

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from accounts.roles import ROLES
from documents import reading, services

from .test_reading_requests import assign
from .test_reading_roles import assign_role
from .test_reviews import fresh

BEFORE = ("documents", "0004_reading")
AFTER = ("documents", "0005_reading_roles")
TABLE = "documents_readingassignment"
# The columns migration 0004 left, as the previous release writes a row.
OLD_INSERT = (
    f"INSERT INTO {TABLE} (document_id, person_id, team_id, added_by_id, added_at, removal_reason)"
    " VALUES (%s, %s, %s, %s, now(), '') RETURNING id"
)


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.migrate([target])


@pytest.fixture
def leaves():
    """Whatever happens, leave the database at the leaf migrations."""
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    yield latest
    MigrationExecutor(connection).migrate(latest)


def applied():
    return MigrationExecutor(connection).loader.applied_migrations


def rows(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def insert_old(document, person=None, team=None, by=None):
    values = [document.pk, person.pk if person else None, team.pk if team else None, by.pk]
    return rows(OLD_INSERT, values)[0][0]


def refused(match, sql, params=()):
    with pytest.raises(DatabaseError, match=match):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)


@pytest.fixture
def parts(module_on, lead, tech, team, document):
    return lead, tech, team, document


@pytest.fixture
def document(module_on, lead, team):
    return services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )


@pytest.mark.django_db(transaction=True)
def test_assignments_made_before_the_migration_are_kept_with_no_role(leaves, parts):
    lead, tech, team, document = parts
    migrate(BEFORE)
    assert AFTER not in applied()
    assert "role" not in {
        column.name
        for column in connection.introspection.get_table_description(connection.cursor(), TABLE)
    }
    person_row = insert_old(document, person=tech, by=lead)
    team_row = insert_old(document, team=team, by=lead)
    rows(
        f"UPDATE {TABLE} SET removed_at = now(), removed_by_id = %s, removal_reason = 'Old.'"
        " WHERE id = %s RETURNING id",
        [lead.pk, team_row],
    )
    before = rows(
        "SELECT id, document_id, person_id, team_id, added_by_id, added_at, removed_at, "
        f"removed_by_id, removal_reason FROM {TABLE} ORDER BY id"
    )
    migrate(AFTER)
    assert AFTER in applied()
    after = rows(
        "SELECT id, document_id, person_id, team_id, added_by_id, added_at, removed_at, "
        f"removed_by_id, removal_reason FROM {TABLE} ORDER BY id"
    )
    assert after == before and [row[0] for row in after] == [person_row, team_row]
    assert rows(f"SELECT role FROM {TABLE} ORDER BY id") == [("",), ("",)]


@pytest.mark.django_db(transaction=True)
def test_the_guard_refuses_changing_the_role_of_an_assignment(leaves, parts):
    lead, tech, team, document = parts
    assignment, _ = assign_role(lead, document, "technical")
    refused(
        "cannot be changed",
        f"UPDATE {TABLE} SET role = 'supervisor' WHERE id = %s",
        [assignment.pk],
    )
    person, _ = assign(lead, document, person=tech)
    refused(
        "cannot be changed", f"UPDATE {TABLE} SET role = 'technical' WHERE id = %s", [person.pk]
    )
    refused(
        "cannot be changed",
        f"UPDATE {TABLE} SET role = '', person_id = %s WHERE id = %s",
        [tech.pk, assignment.pk],
    )
    assert rows(f"SELECT role FROM {TABLE} WHERE id = %s", [assignment.pk]) == [("technical",)]
    refused("cannot be deleted", f"DELETE FROM {TABLE} WHERE id = %s", [assignment.pk])


@pytest.mark.django_db(transaction=True)
def test_a_removed_role_assignment_still_cannot_be_changed(leaves, parts):
    lead, _, _, document = parts
    assignment, _ = assign_role(lead, document, "technical")
    reading.remove_assignment(
        actor=lead,
        document=fresh(document),
        assignment_id=assignment.pk,
        reason="First.",
        expected_revision=fresh(document).revision,
    )
    refused(
        "removed reading assignment cannot be changed",
        f"UPDATE {TABLE} SET removal_reason = 'Other.' WHERE id = %s",
        [assignment.pk],
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "target",
    ["team_and_role", "person_and_role", "unknown_role", "no_target", "person_and_team"],
)
def test_the_check_constraint_refuses_the_wrong_targets(leaves, parts, target):
    lead, tech, team, document = parts
    values = {
        "team_and_role": (None, team.pk, "technical"),
        "person_and_role": (tech.pk, None, "technical"),
        "unknown_role": (None, None, "janitor"),
        "no_target": (None, None, ""),
        "person_and_team": (tech.pk, team.pk, ""),
    }[target]
    refused(
        "document_reading_one_target",
        f"INSERT INTO {TABLE} (document_id, person_id, team_id, role, added_by_id, added_at,"
        " removal_reason) VALUES (%s, %s, %s, %s, %s, now(), '')",
        [document.pk, *values, lead.pk],
    )
    assert rows(f"SELECT count(*) FROM {TABLE}") == [(0,)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("role", ROLES)
def test_each_laboratory_role_is_accepted_by_the_constraint(leaves, parts, role):
    lead, _, _, document = parts
    (row,) = rows(
        f"INSERT INTO {TABLE} (document_id, role, added_by_id, added_at, removal_reason)"
        " VALUES (%s, %s, %s, now(), '') RETURNING role",
        [document.pk, role, lead.pk],
    )
    assert row == (role,)


@pytest.mark.django_db(transaction=True)
def test_the_same_role_twice_in_force_is_refused_by_the_database(leaves, parts):
    lead, _, _, document = parts
    sql = (
        f"INSERT INTO {TABLE} (document_id, role, added_by_id, added_at, removal_reason)"
        " VALUES (%s, 'technical', %s, now(), '')"
    )
    rows(sql + " RETURNING id", [document.pk, lead.pk])
    refused("document_reading_role_once", sql, [document.pk, lead.pk])


@pytest.mark.django_db(transaction=True)
def test_a_row_written_without_the_role_column_has_no_role(leaves, parts):
    """The previous release, still serving during the upgrade, does not name the column."""
    lead, tech, team, document = parts
    person_row = insert_old(document, person=tech, by=lead)
    team_row = insert_old(document, team=team, by=lead)
    assert rows(f"SELECT id, role FROM {TABLE} ORDER BY id") == [(person_row, ""), (team_row, "")]
    # Today's code reads them as assignments to a person and to a team.
    assert sorted(reading.assigned_people(fresh(document))) == [tech.pk]


@pytest.mark.django_db(transaction=True)
def test_reversal_is_refused_while_any_assignment_names_a_role(leaves, parts):
    lead, _, _, document = parts
    assignment, _ = assign_role(lead, document, "technical")
    with pytest.raises(DatabaseError, match="0005 cannot be reversed"):
        migrate(BEFORE)
    assert AFTER in applied()
    assert rows(f"SELECT role FROM {TABLE}") == [("technical",)]
    # Even once the assignment was removed: the row stays on record.
    MigrationExecutor(connection).migrate(leaves)
    reading.remove_assignment(
        actor=lead,
        document=fresh(document),
        assignment_id=assignment.pk,
        reason="Gone.",
        expected_revision=fresh(document).revision,
    )
    with pytest.raises(DatabaseError, match="0005 cannot be reversed"):
        migrate(BEFORE)
    assert AFTER in applied()
    assert rows(f"SELECT role FROM {TABLE}") == [("technical",)]


@pytest.mark.django_db(transaction=True)
def test_reversal_succeeds_without_roles_and_the_guard_of_0004_returns(leaves, parts):
    lead, tech, team, document = parts
    person, _ = assign(lead, document, person=tech)
    assign(lead, document, team=team)
    migrate(BEFORE)
    assert AFTER not in applied() and BEFORE in applied()
    assert [r[0] for r in rows(f"SELECT person_id FROM {TABLE} ORDER BY id")] == [tech.pk, None]
    refused(
        "cannot be changed",
        f"UPDATE {TABLE} SET document_id = document_id + 1000 WHERE id = %s",
        [person.pk],
    )
    refused("cannot be deleted", f"DELETE FROM {TABLE} WHERE id = %s", [person.pk])
    # An assignment from the previous release is still accepted, and forward works again.
    insert_old(document, person=lead, by=lead)
    migrate(AFTER)
    assert AFTER in applied()
    assert rows(f"SELECT role FROM {TABLE} ORDER BY id") == [("",), ("",), ("",)]
    # Restore the full schema before using the current application service.
    MigrationExecutor(connection).migrate(leaves)
    assign_role(lead, document, "technical")
    assert rows(f"SELECT count(*) FROM {TABLE} WHERE role = 'technical'") == [(1,)]
