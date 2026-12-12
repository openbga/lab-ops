"""Publication, scope and historical evidence for form-specific decision tables."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.models.deletion import ProtectedError

from accounts.acting import close_access
from accounts.models import User
from approvals.models import Step
from clients.models import Client
from decision_tables import approvers, services
from decision_tables.models import DecisionTable, DecisionTableRecipient
from region_access.models import RegionGrant, RegionPolicy
from request_forms.models import FieldKind, RequestTemplate, TemplateField
from routing.facts import sample_facts
from routing.fields import load_catalog
from routing.locks import hold_rules
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(staff):
    return staff("table-publisher", "admin")


@pytest.fixture
def template():
    group = RequestCategory.objects.create(name="Office", key="office")
    category = RequestCategory.objects.create(name="Orders", key="orders", parent=group)
    return RequestTemplate.objects.create(name="Supply order", key="order", category=category)


def submission(admin, template, csv, table=None, name="Order review"):
    data = dict(
        actor=admin,
        template=template,
        purpose="approvers",
        name=name,
        content=csv.encode(),
        table_id=table and table.pk,
    )
    preview = services.preview_import(**data)
    return data | dict(
        expected_version=preview.expected_version,
        digest=preview.digest,
        reason="Regional coverage",
    )


def form_field(template):
    return TemplateField.objects.create(
        template=template, label="Quantity", key="quantity", kind=FieldKind.NUMBER
    )


def test_mixed_results_one_query_boundaries_and_no_match(
    admin, template, staff, django_assert_num_queries
):
    field = form_field(template)
    key = f"answer.{field.pk}"
    member = staff("office-helper", "technical")
    team = Team.objects.create(name="Office", slug="office")
    TeamMembership.objects.create(team=team, user=member)
    csv = (
        f"{key},approver_team,approvers\n"
        f"1.5..2.0001,{team.pk},{member.pk} {admin.pk}\n"
        f"2.0002,,{member.pk}\n"
        f"3,{team.pk},\n"
    )
    version = services.import_table(**submission(admin, template, csv))
    assert (
        approvers.validate_table(
            actor=admin, template=template, table=version.table
        ).current_version
        == version
    )
    catalog = load_catalog(actor=admin)
    for endpoint in ("1.5", "2.0001"):
        with django_assert_num_queries(1):
            hit = approvers.lookup(version, sample_facts({key: endpoint}, catalog))
            assert hit.approver_ids == sorted([admin.pk, member.pk])
            assert hit.team_id == team.pk and hit.number == 2
    assert not approvers.lookup(version, sample_facts({}, catalog))
    assert approvers.lookup(version, sample_facts({key: "2.0002"}, catalog)).team_id is None
    assert approvers.lookup(version, sample_facts({key: "3"}, catalog)).approver_ids == []
    with pytest.raises(ValidationError, match="overlap"):
        submission(admin, template, csv.replace("2.0002", "2.0001"), version.table)
    with pytest.raises(ValidationError, match="routing"):
        services.lookup(version, sample_facts({}, catalog))
    with pytest.raises(PermissionDenied):
        approvers.validate_table(actor=member, template=template, table=version.table)
    with pytest.raises(ValidationError, match="approval table"):
        approvers.validate_table(actor=admin, template=template, table=None)
    field.holds_patient_information = True
    field.save()
    with pytest.raises(ValidationError, match="Column 1"):
        approvers.validate_table(actor=admin, template=template, table=version.table)


def test_rejects_other_form_and_wrong_purpose(admin, template):
    other = RequestTemplate.objects.create(
        name="Courier", key="courier", category=template.category
    )
    field = form_field(other)
    header = f"priority,approvers\nhigh,{admin.pk}"
    with pytest.raises(ValidationError, match="selected ticket form"):
        submission(admin, template, f"answer.{field.pk},approvers\n,{admin.pk}")
    with pytest.raises(ValidationError, match="selected ticket form"):
        submission(admin, template, f"form,approvers\n{other.pk},{admin.pk}")
    with pytest.raises(ValidationError, match="output column"):
        submission(admin, template, "priority,set_priority\nhigh,low")
    with pytest.raises(ValidationError, match="Column 3"):
        submission(admin, template, f"priority,approvers,set_priority\nhigh,{admin.pk},low")
    with pytest.raises(ValidationError, match="active ticket form"):
        submission(admin, None, header)
    previewed = submission(admin, template, header)
    with pytest.raises(ValidationError, match="Preview"):
        services.import_table(**(previewed | {"template": other}))
    version = services.import_table(**previewed)
    with pytest.raises(ValidationError, match="approval table"):
        approvers.validate_table(actor=admin, template=other, table=version.table)
    assert not approvers.available_tables(admin, other).exists()
    with pytest.raises(ValidationError, match="Preview"):
        submission(admin, other, header, version.table)
    data = dict(actor=admin, name="Dispatch", content=b"priority,set_priority\nhigh,low")
    preview = services.preview_import(**data)
    routing = services.import_table(
        **data, reason="Route", digest=preview.digest, expected_version=0
    )
    with pytest.raises(ValidationError, match="approval table"):
        approvers.lookup(routing, {})
    with pytest.raises(ValidationError, match="approval table"):
        approvers.validate_table(actor=admin, template=template, table=routing.table)


def test_unavailable_or_invalid_staff_and_team_codes(admin, template, portal_user, client_org):
    portal = portal_user(client_org)
    roleless = User.objects.create_user("no-role")
    team = Team.objects.create(name="Empty", slug="empty")
    retired = Team.objects.create(name="Retired", slug="retired", is_active=False)
    for code in (
        "",
        "=1+1",
        "-4",
        "7.5",
        "12345678901234567890",
        str(2**63),
        "١",
        f"{admin.pk} {admin.pk}",
        str(portal.pk),
        str(roleless.pk),
    ):
        with pytest.raises(ValidationError, match="Row 2"):
            submission(admin, template, f"priority,approvers\nhigh,{code}")
    for target in (team, retired):
        with pytest.raises(ValidationError, match="Row 2"):
            submission(admin, template, f"priority,approver_team\nhigh,{target.pk}")
    assert not DecisionTable.objects.exists()


def test_replacement_keeps_old_match_and_advances_active_form_revision(admin, staff, template):
    helper = staff("order-helper", "technical")
    first = services.import_table(
        **submission(admin, template, f"priority,approvers\nhigh,{helper.pk}")
    )
    Step.objects.create(
        template=template, key="review", position=1, name="Review", table=first.table
    )
    edit = submission(admin, template, f"priority,approvers\nhigh,{admin.pk}", first.table)
    preview = services.preview_import(
        actor=admin, name=first.table.name, table_id=first.table_id, content=edit["content"]
    )
    assert preview.changed == 1 and preview.differences[0].old_people == str(helper.pk)
    latest = services.import_table(**edit)
    template.refresh_from_db()
    assert template.revision == 2
    facts = sample_facts({"priority": "high"}, load_catalog())
    assert approvers.lookup(first, facts).approver_ids == [helper.pk]
    assert approvers.lookup(latest, facts).approver_ids == [admin.pk]
    assert first.table.current_version_id == first.pk
    assert (
        services.export_version(actor=admin, version_id=first.pk).splitlines()[-1]
        == f"high,{helper.pk}".encode()
    )
    assert (
        approvers.validate_table(actor=admin, template=template, table=first.table).current_version
        == latest
    )
    with pytest.raises(ValidationError, match="Preview"):
        services.import_table(**edit)


def test_deactivation_blocks_confirmation_and_binding_keeps_match(admin, staff, template):
    helper = staff("office-editor", "technical")
    csv = f"priority,approvers\nhigh,{helper.pk}"
    version = services.import_table(**submission(admin, template, csv))
    edit = submission(admin, template, csv, version.table)
    assert not approvers.has_unstaffed_rows(version.table)
    User.objects.filter(pk=helper.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active staff"):
        services.import_table(**edit)
    with pytest.raises(ValidationError, match="active staff"):
        approvers.validate_table(actor=admin, template=template, table=version.table)
    assert approvers.has_unstaffed_rows(version.table)
    row = approvers.lookup(version, sample_facts({"priority": "high"}, load_catalog()))
    assert row.approver_ids == [helper.pk]
    assert not approvers.has_approver(template, row)


def test_restricted_category_needs_both_team_and_placement_proof(regional_network, staff, template):
    network = regional_network
    admin = network.admin
    north = network.teams["NORTH"]
    member = staff("north-member", "technical")
    outsider = staff("not-north", "technical")
    TeamMembership.objects.create(team=north, user=member)
    category = template.category
    category.default_team = north
    category.is_restricted = True
    category.save()
    assert set(approvers.eligible_users(template)) == {member, admin}
    assert set(approvers.eligible_teams(template)) == {north}
    with pytest.raises(ValidationError, match="Row 2"):
        submission(admin, template, f"priority,approvers\nhigh,{outsider.pk}")
    with pytest.raises(ValidationError, match="Row 2"):
        submission(admin, template, f"priority,approver_team\nhigh,{network.teams['MAIN'].pk}")
    edit = submission(admin, template, f"priority,approvers\nhigh,{member.pk}")
    RegionPolicy.objects.create(is_enabled=True)
    assert not approvers.eligible_users(template).exists()
    assert not approvers.eligible_teams(template).exists()
    with pytest.raises(ValidationError, match="Row 2"):
        services.import_table(**edit)
    with pytest.raises(ValidationError, match="Row 2"):
        submission(admin, template, f"country,approvers\nCA,{member.pk}")
    submission(admin, template, f"laboratory,approver_team\n{north.laboratory_id},{north.pk}")
    south = network.regions["SOUTH"]
    with pytest.raises(ValidationError, match="Row 2"):
        submission(admin, template, f"region,approvers\n{south.pk},{member.pk}")
    RegionGrant.objects.create(user=member, region=south, granted_by=admin)
    submission(admin, template, f"region,approvers\n{south.pk},{member.pk}")
    RegionGrant.objects.create(user=member, region=None, granted_by=admin)
    approvers.validate_recipients(template, {member.pk}, north.pk)
    assert set(approvers.eligible_teams(template)) == {north}


def test_directory_scope_applies_to_whole_approval_version(regional_network, template):
    actor = regional_network.admin
    org = Client.objects.create(name="Remote office", country="AU")
    csv = f"client,approvers\n{org.pk},{actor.pk}"
    version = services.import_table(**submission(actor, template, csv))
    assert list(approvers.available_tables(actor, template)) == [version.table]
    RegionPolicy.objects.create(is_enabled=True)
    assert not approvers.available_tables(actor, template).exists()
    with pytest.raises(ValidationError, match="directory"):
        approvers.validate_table(actor=actor, template=template, table=version.table)
    with pytest.raises(ValidationError, match="Row 2, client"):
        submission(actor, template, csv, name="Second")
    with pytest.raises(PermissionDenied):
        services.export_version(actor=actor, version_id=version.pk)
    with pytest.raises(PermissionDenied):
        submission(actor, template, f"priority,approvers\nhigh,{actor.pk}", version.table)


@pytest.mark.django_db(transaction=True)
def test_recipient_history_has_fixed_protected_references(admin, staff, template):
    member = staff("reviewer", "technical")
    version = services.import_table(
        **submission(admin, template, f"priority,approvers\nhigh,{member.pk}")
    )
    row = version.rows.get()
    assert row.approver_ids == [member.pk]
    with pytest.raises(ProtectedError):
        member.delete()
    with pytest.raises(DatabaseError, match="missing from the approval row"), transaction.atomic():
        DecisionTableRecipient.objects.create(row=row, user=admin)
    with pytest.raises(DatabaseError, match="cannot be updated or deleted"), transaction.atomic():
        row.recipients.all().delete()
    with pytest.raises(DatabaseError, match="purpose and ticket form"), transaction.atomic():
        DecisionTable.objects.filter(pk=version.table_id).update(purpose="routing", template=None)


@pytest.mark.django_db(transaction=True)
def test_busy_recipients_refuse_publication_without_blocking_rules(admin, staff, template):
    member = staff("busy", "technical")
    edit = submission(admin, template, f"priority,approvers\nhigh,{member.pk}")

    def publish():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                services.import_table(**edit)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        close_access([member.pk])
        with pytest.raises(ValidationError, match="access is changing"):
            pool.submit(publish).result(timeout=10)
        assert hold_rules(nowait=True)
        assert not DecisionTable.objects.exists()


def test_staff_directory_and_team_reference_exclude_unavailable_accounts(
    admin, client, staff, portal_user, client_org
):
    from django.urls import reverse

    member = staff("available-helper", "technical")
    portal_user(client_org, name="hidden-portal")
    former = staff("former-helper", "technical")
    User.objects.filter(pk=former.pk).update(is_active=False)
    team = Team.objects.create(name="Capable staff", slug="capable")
    Team.objects.create(name="Unstaffed team", slug="unstaffed")
    TeamMembership.objects.create(team=team, user=member)
    client.force_login(admin)
    staff_url = reverse("decision_tables:column-reference", args=["approvers"])
    team_url = reverse("decision_tables:column-reference", args=["approver_team"])
    page = client.get(staff_url)
    assert b"available-helper" in page.content
    assert b"hidden-portal" not in page.content and b"former-helper" not in page.content
    page = client.get(team_url)
    assert b"Capable staff" in page.content and b"Unstaffed team" not in page.content
    client.force_login(member)
    assert client.get(staff_url).status_code == client.get(team_url).status_code == 403


def test_team_removal_before_recipient_gates_is_rechecked(admin, staff, template, monkeypatch):
    member = staff("helper", "technical")
    team = Team.objects.create(name="Order processing", slug="orders")
    membership = TeamMembership.objects.create(team=team, user=member)
    edit = submission(admin, template, f"priority,approver_team\nhigh,{team.pk}")
    hold = approvers.try_hold_access

    def remove_while_waiting(ids):
        assert member.pk in ids
        membership.delete()
        return hold(ids)

    monkeypatch.setattr(approvers, "try_hold_access", remove_while_waiting)
    with pytest.raises(ValidationError, match="staffed team"):
        services.import_table(**edit)
    assert not DecisionTable.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_database_rejects_cross_purpose_revision_and_missing_recipients(admin, template):
    from decision_tables.models import DecisionTableRow, DecisionTableVersion
    from routing.models import Rule, RuleRevision

    version = services.import_table(
        **submission(admin, template, f"priority,approvers\nhigh,{admin.pk}")
    )
    with pytest.raises(DatabaseError, match="routing table"), transaction.atomic():
        RuleRevision.objects.create(
            rule=Rule.objects.create(position=1),
            actor=admin,
            number=1,
            name="Dispatch",
            conditions={"all": []},
            table=version.table,
            event="created",
            position=1,
            reason="New rule",
            operation="added",
        )
    with pytest.raises(DatabaseError, match="named staff"), transaction.atomic():
        second = DecisionTableVersion.objects.create(
            table=version.table,
            actor=admin,
            reason="Replacement",
            number=2,
            columns=version.columns,
            outputs=version.outputs,
            row_count=1,
            number_columns=[],
        )
        row = version.rows.get()
        DecisionTableRow.objects.create(
            version=second,
            cells=row.cells,
            tokens=row.tokens,
            ranges=row.ranges,
            number=2,
        )
        DecisionTable.objects.filter(pk=version.table_id).update(current_version=second)
    assert DecisionTableVersion.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_ten_thousand_rows_load_recipients_in_one_lookup(
    admin, template, django_assert_num_queries, django_assert_max_num_queries
):
    key = f"answer.{form_field(template).pk}"
    csv = f"{key},approvers\n" + "".join(f"{n}..{n}.9999,{admin.pk}\n" for n in range(10_000))
    version = services.import_table(**submission(admin, template, csv))
    facts = sample_facts({key: "9999.9999"}, load_catalog())
    with django_assert_num_queries(1):
        row = approvers.lookup(version, facts)
        assert row.number == 10_001 and row.approver_ids == [admin.pk]
    with django_assert_max_num_queries(25):
        preview = services.preview_import(
            actor=admin, name=version.table.name, table_id=version.table_id, content=csv.encode()
        )
    assert preview.unchanged == 10_000 and not preview.differences


def test_directory_change_hides_only_prior_approval_export(regional_network, template, client):
    from django.urls import reverse

    actor = regional_network.admin
    org = Client.objects.create(name="Other office", country="AU")
    original = services.import_table(
        **submission(actor, template, f"client,approvers\n{org.pk},{actor.pk}")
    )
    active = services.import_table(
        **submission(actor, template, f"priority,approvers\nhigh,{actor.pk}", original.table)
    )
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(actor)
    detail = client.get(reverse("decision_tables:table-detail", args=[active.table_id]))
    assert b"Export version 1 CSV" not in detail.content
    assert b"Export version 2 CSV" in detail.content
    assert (
        client.get(reverse("decision_tables:version-export", args=[active.table_id, 1])).status_code
        == 404
    )
    assert services.export_version(actor=actor, version_id=active.pk)
    assert list(approvers.available_tables(actor, template)) == [active.table]


def test_ordinary_approval_placements_with_team_and_location_limits(
    regional_network, staff, template
):
    from teams.models import TeamPolicy

    admin = regional_network.admin
    north = regional_network.teams["NORTH"]
    person = staff("desk-cover", "technical")
    TeamMembership.objects.create(team=north, user=person)
    TeamPolicy.objects.create(is_enabled=True)
    RegionPolicy.objects.create(is_enabled=True)
    # Ordinary steps can name locally covered staff. The actual ticket determines access.
    assert person in approvers.eligible_users(template)
    assert north in approvers.eligible_teams(template)
    approvers.validate_recipients(template, {person.pk}, north.pk)
    submission(admin, template, f"laboratory,approver_team\n{north.laboratory_id},{north.pk}")
