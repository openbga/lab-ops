"""Rule table publication, exact and wildcard lookups, and immutable row provenance."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, OperationalError, connection, connections, transaction

from core.models import AuditEvent
from decision_tables.matching import matching_rows
from decision_tables.models import DecisionTable, DecisionTableRow, DecisionTableVersion
from decision_tables.services import (
    MAX_BYTES,
    export_version,
    import_table,
    lookup,
    preview_import,
)
from request_forms.models import FieldKind, RequestTemplate, TemplateField
from routing.facts import sample_facts
from routing.fields import load_catalog
from routing.locks import hold_rules
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db
ORIGINAL = b"client_state,set_priority\nNY,high\nCA,normal\nPA,low\n"
REPLACEMENT = b"client_state,set_priority\nCA,normal\nNY,urgent\nNJ,high\n"


@pytest.fixture
def admin(staff):
    return staff("table-admin", "admin")


@pytest.fixture
def answer():
    group = RequestCategory.objects.create(name="Questions", key="questions")
    category = RequestCategory.objects.create(name="Orders", key="orders", parent=group)
    form = RequestTemplate.objects.create(name="Supply order", key="order", category=category)

    def add(name, kind=FieldKind.NUMBER, **kwargs):
        field = TemplateField.objects.create(
            template=form, label=name, key=name, kind=kind, **kwargs
        )
        return f"answer.{field.pk}"

    return add


def submission(actor, content=ORIGINAL, table_id=None):
    data = dict(actor=actor, name="Regions", content=content, table_id=table_id)
    preview = preview_import(**data)
    return dict(
        **data,
        expected_version=preview.expected_version,
        digest=preview.digest,
        reason="Updated coverage",
    )


def test_preview_import_export_and_attribution(admin):
    data = submission(admin)
    assert not DecisionTable.objects.exists()
    assert not AuditEvent.objects.filter(action="decision_table.imported").exists()
    original = import_table(**data)
    preview = preview_import(
        actor=admin, name="Regions", table_id=original.table_id, content=REPLACEMENT
    )
    assert preview.expected_version == 1
    assert (preview.added, preview.changed, preview.removed, preview.unchanged) == (1, 1, 1, 1)
    assert [(d.action, d.before, d.after) for d in preview.differences] == [
        ("Changed", 2, 3),
        ("Added", None, 4),
        ("Removed", 4, None),
    ]
    assert original.table.versions.count() == 1
    newer = import_table(**submission(admin, REPLACEMENT, original.table_id))
    assert DecisionTable.objects.get().current_version == newer
    assert (newer.number, newer.row_count, newer.actor) == (2, 3, admin)
    assert newer.reason == "Updated coverage"
    assert newer.created_at >= original.created_at
    catalog = load_catalog()
    new_york = sample_facts({"client_state": "NY"}, catalog)
    assert lookup(original, new_york).priority == "high"
    assert lookup(newer, new_york).priority == "urgent"
    assert lookup(newer, sample_facts({"client_state": "PA"}, catalog)) is None
    assert lookup(newer, sample_facts({}, catalog)) is None
    for version, content in ((original, ORIGINAL), (newer, REPLACEMENT)):
        exported = export_version(actor=admin, version_id=version.pk)
        assert exported.splitlines() == content.splitlines()
    event = AuditEvent.objects.get(action="decision_table.imported", after__version=2)
    assert event.actor == admin and event.object_id == str(original.table_id)
    assert event.before == {"version": 1}
    assert event.after == {
        "name": "Regions",
        "version": 2,
        "version_id": newer.pk,
        "rows": 3,
        "columns": ["client_state"],
        "outputs": ["set_priority"],
    }
    assert event.reason == newer.reason


def test_typed_lookup_uses_all_columns_and_allows_empty_cells(
    admin, answer, django_assert_num_queries
):
    first, second = answer("Supply"), answer("Other")
    standard = answer("Standard", FieldKind.YES_NO)
    items = answer("Items", FieldKind.MULTIPLE_CHOICE, choices=["Boxes", "Labels"])
    team = Team.objects.create(slug="couriers", name="Couriers")
    content = (
        f"{first},{second},{standard},{items},client_state,team,set_priority\n"
        f"-1.01..2.0001,5..10,no,Boxes,NY,{team.pk},urgent\n"
        "2.0002,,yes,,, ,normal\n"
        f",-0.5..4,no,Labels,,{team.pk},\n"
    ).encode()
    version = import_table(**submission(admin, content))
    catalog = load_catalog()
    for endpoint in ("-1.01", "2.0001"):
        facts = sample_facts(
            {
                first: endpoint,
                second: "5",
                standard: "no",
                items: ["Boxes", "Labels"],
                "client_state": "NY",
            },
            catalog,
        )
        with django_assert_num_queries(1):
            row = lookup(version, facts)
        assert (row.number, row.team_id, row.priority) == (2, team.pk, "urgent")
    row = lookup(version, sample_facts({first: "2.0002", standard: "yes"}, catalog))
    assert (row.number, row.team_id, row.priority) == (3, None, "normal")
    row = lookup(version, sample_facts({second: "0", standard: "no", items: ["Labels"]}, catalog))
    assert (row.number, row.team_id, row.priority) == (4, team.pk, "")
    assert (
        lookup(version, sample_facts({second: "0", standard: "no", items: ["Boxes"]}, catalog))
        is None
    )
    assert lookup(version, sample_facts({}, catalog)) is None


@pytest.mark.parametrize(
    "rows",
    [
        "NY,phone,high\nNY,phone,high",
        ",portal,normal\nNY,,high",
        "NY,,high\n,,low",
    ],
)
def test_any_discrete_overlap_is_refused_with_both_rows(admin, rows):
    with pytest.raises(ValidationError, match="Rows 2 and 3 overlap"):
        submission(admin, f"client_state,channel,set_priority\n{rows}\n".encode())


def test_ranges_crossing_and_touching_at_a_boundary_conflict(admin, answer):
    column = answer("Quantity")
    for bounds in ("1..2", "2.0", "1.1..1.3", "-3..2.100", ""):
        content = f"{column},set_priority\n10,low\n1..2,normal\n{bounds},high\n"
        with pytest.raises(ValidationError, match="Rows (2|3) and 4 overlap"):
            submission(admin, content.encode())


def test_multiselect_cannot_disambiguate_rows(admin, answer):
    column = answer("Items", FieldKind.MULTIPLE_CHOICE, choices=["Boxes", "Labels"])
    with pytest.raises(ValidationError, match="Rows 2 and 3 overlap"):
        submission(admin, f"{column},set_priority\nBoxes,normal\nLabels,high\n".encode())


def test_ten_thousand_numeric_ranges_have_one_indexed_lookup(
    admin, answer, django_assert_num_queries, django_assert_max_num_queries
):
    column = answer("Quantity")
    content = f"{column},set_priority\n" + "".join(f"{n}..{n}.9999,normal\n" for n in range(10_000))
    version = import_table(**submission(admin, content.encode()))
    assert version.row_count == 10_000
    catalog = load_catalog()
    facts = sample_facts({column: "9999.9999"}, catalog)
    with django_assert_num_queries(1):
        assert lookup(version, facts).number == 10_001
    with django_assert_num_queries(1):
        assert lookup(version, sample_facts({column: "10000"}, catalog)) is None
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE decision_tables_decisiontablerow")
    assert "decision_row_range" in matching_rows(version, facts).explain()
    # Comparing an existing file loads the catalog and all prior rows in a
    # bounded number of queries, including on a second 10,000-row upload.
    with django_assert_max_num_queries(20):
        preview = preview_import(
            actor=admin, name="Regions", table_id=version.table_id, content=content.encode()
        )
    assert preview.unchanged == 10_000 and not preview.differences
    with pytest.raises(ValidationError, match="10,000"):
        submission(admin, (content + "10000,normal\n").encode(), version.table_id)


def test_ten_thousand_discrete_rows_have_one_indexed_lookup(admin, django_assert_num_queries):
    # One hundred category codes by fifty states by two request channels.
    from core.vocabulary import US_STATES

    group = RequestCategory.objects.create(key="source", name="Source")
    categories = RequestCategory.objects.bulk_create(
        [RequestCategory(key=f"example-{i}", name=f"Example {i}", parent=group) for i in range(100)]
    )
    content = "category,site_state,channel,set_priority\n" + "".join(
        f"{category.pk},{state},{channel},low\n"
        for category in categories
        for state, _ in US_STATES[:50]
        for channel in ("phone", "portal")
    )
    version = import_table(**submission(admin, content.encode()))
    assert version.row_count == 10_000
    facts = sample_facts(
        {
            "category": str(categories[-1].pk),
            "site_state": US_STATES[49][0],
            "channel": "portal",
        },
        load_catalog(),
    )
    with django_assert_num_queries(1):
        assert lookup(version, facts).number == 10_001
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE decision_tables_decisiontablerow")
    assert "decision_row_tokens" in matching_rows(version, facts).explain()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"\xff", "UTF-8"),
        (b"\0", "null characters"),
        (b"channel,team\n", "data row"),
        (b"channel,channel,team\n,,5", "different name"),
        (b"channel,set_priority\nphone", "Row 2"),
        (b'channel,set_priority\n"unterminated', "CSV formatting"),
        (b"set_priority\nnormal", "input columns"),
        (b"priority\nnormal", "output column"),
        (b"channel,team\nphone,", "Row 2 needs"),
        (b"unknown,set_priority\nmystery,low", "Column 1"),
        (b"channel,set_priority\nphone,intermediate", "Row 2, set_priority"),
        (b"channel,set_priority\nmissing,high", "Row 2, channel"),
        (b"channel,team\nphone,9999999999999999999999", "Row 2, team"),
        (b"category,set_priority\n-1,high", "formulas"),
        (b"client_state,set_priority\nZZ,high", "Row 2, client_state"),
    ],
)
def test_invalid_headers_codes_and_files_store_nothing(admin, content, message):
    with pytest.raises(ValidationError, match=message):
        submission(admin, content)
    assert not DecisionTable.objects.exists()


def test_invalid_numeric_or_disallowed_answer_inputs(admin, answer):
    column = answer("Numeric")
    for value in ("2..1", "1..2..3", "1..", "1.00001", "1e5", "NaN", "=SUM(A1)"):
        with pytest.raises(ValidationError, match=f"Row 2, {column}"):
            submission(admin, f"{column},set_priority\n{value},high".encode())
    for excluded in (
        answer("Secret", holds_patient_information=True),
        answer("Notes", FieldKind.SHORT_TEXT),
    ):
        with pytest.raises(ValidationError, match="Column 1"):
            submission(admin, f"{excluded},set_priority\n,normal".encode())
    choices = answer("Options", FieldKind.CHOICE, choices=["=1+1", "Ordinary"])
    with pytest.raises(ValidationError, match="formulas"):
        submission(admin, f"{choices},set_priority\n=1+1,high".encode())
    with pytest.raises(ValidationError, match="4 MiB"):
        submission(admin, b"x" * (MAX_BYTES + 1))


def test_import_revalidates_actor_destination_preview_and_team(admin, staff):
    team = Team.objects.create(slug="collection", name="Collection")
    data = submission(admin, f"channel,team\nphone,{team.pk}".encode())
    for change in [
        {"actor": staff("another-admin", "admin")},
        {"name": "Different"},
        {"content": REPLACEMENT},
        {"digest": ""},
        {"expected_version": 1},
    ]:
        with pytest.raises(ValidationError, match="Preview"):
            import_table(**(data | change))
    with pytest.raises(ValidationError, match="reason"):
        import_table(**(data | {"reason": " "}))
    Team.objects.filter(pk=team.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active team"):
        import_table(**data)
    assert not DecisionTable.objects.exists()


def test_stale_preview_and_names_are_refused(admin):
    version = import_table(**submission(admin))
    edit = submission(admin, REPLACEMENT, version.table_id)
    import_table(**edit)
    with pytest.raises(ValidationError, match="Preview"):
        import_table(**edit)
    with pytest.raises(ValidationError, match="this name"):
        preview_import(actor=admin, name="REGIONS", content=ORIGINAL)
    assert DecisionTableVersion.objects.count() == 2


def test_read_and_publish_recheck_admin_even_if_the_user_object_is_stale(admin, staff):
    version = import_table(**submission(admin))
    edit = submission(admin, REPLACEMENT, version.table_id)
    admin.groups.clear()
    for user in (staff("supervisor", "supervisor"), admin):
        with pytest.raises(PermissionDenied):
            submission(user, ORIGINAL, version.table_id)
        with pytest.raises(PermissionDenied):
            export_version(actor=user, version_id=version.pk)
        with pytest.raises(PermissionDenied):
            import_table(**(edit | {"actor": user}))
    assert DecisionTableVersion.objects.count() == 1


def test_audit_failure_leaves_current_version_and_rows_untouched(admin):
    version = import_table(**submission(admin))
    change = submission(admin, REPLACEMENT, version.table_id)
    with patch("decision_tables.services.record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError, match="audit failed"):
            import_table(**change)
    assert DecisionTable.objects.get().current_version == version
    assert DecisionTableVersion.objects.count() == 1
    assert DecisionTableRow.objects.count() == 3


def test_history_protected_even_when_bypassing_services(admin):
    version = import_table(**submission(admin))
    rows = version.rows.all()
    versions = DecisionTableVersion.objects.filter(pk=version.pk)
    for operation in (
        lambda: versions.update(reason="Rewritten"),
        lambda: versions._raw_delete(versions.db),
        lambda: rows.update(priority="urgent"),
        rows.delete,
    ):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
        ):
            operation()
    with pytest.raises(DatabaseError, match="beyond"), transaction.atomic():
        rows.create(version=version, number=5, cells={}, priority="low", tokens=[], ranges=[])


@pytest.mark.django_db(transaction=True)
def test_table_publication_waits_for_the_pass_reading_rules(admin):
    version = import_table(**submission(admin))
    edit = submission(admin, REPLACEMENT, version.table_id)

    def change():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '300ms'")
                return import_table(**edit)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            hold_rules()
            with pytest.raises(OperationalError, match="lock timeout"):
                pool.submit(change).result(timeout=15)
            assert DecisionTable.objects.get().current_version == version
        assert pool.submit(change).result(timeout=15).number == 2


@pytest.mark.django_db(transaction=True)
def test_only_the_latest_complete_version_of_the_same_table_can_be_published(admin):
    first = import_table(**submission(admin))
    latest = import_table(**submission(admin, REPLACEMENT, first.table_id))
    data = dict(actor=admin, name="Other table", content=REPLACEMENT)
    preview = preview_import(**data)
    other = import_table(
        **data, expected_version=0, digest=preview.digest, reason="Additional coverage"
    )
    tables = DecisionTable.objects.filter(pk=first.table_id)
    for wrong in [None, first, other]:
        with pytest.raises(DatabaseError, match="latest version"), transaction.atomic():
            tables.update(current_version=wrong)
    with pytest.raises(DatabaseError, match="name is fixed"), transaction.atomic():
        tables.update(name="Changed name")
    with pytest.raises(DatabaseError, match="all its rows"), transaction.atomic():
        incomplete = DecisionTableVersion.objects.create(
            table_id=first.table_id,
            number=3,
            columns=["client_state"],
            outputs=["set_priority"],
            number_columns=[],
            row_count=1,
            actor=admin,
            reason="Missing rows",
        )
        tables.update(current_version=incomplete)
    assert tables.get().current_version == latest


def test_changed_answer_kind_cannot_turn_a_unique_match_into_two(admin, answer):
    column = answer("Item", FieldKind.CHOICE, choices=["Labels", "Boxes"])
    content = f"{column},set_priority\nLabels,normal\nBoxes,high".encode()
    version = import_table(**submission(admin, content))
    assert lookup(version, sample_facts({column: "Labels"}, load_catalog())).number == 2
    # A field with no captured answers may change type.
    TemplateField.objects.filter(pk=column.split(".")[1]).update(kind=FieldKind.MULTIPLE_CHOICE)
    current = sample_facts({column: ["Labels", "Boxes"]}, load_catalog())
    assert lookup(version, current) is None
    with pytest.raises(ValidationError, match="overlap"):
        submission(admin, content, version.table_id)
