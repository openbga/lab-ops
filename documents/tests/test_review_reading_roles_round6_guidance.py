"""Mixed group grants name the stored groups in the account and reading records."""

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.urls import reverse

from accounts.models import User
from core.models import AuditEvent
from documents.models import ReadingRequest

from .test_reading_roles import asked_events, assign_role, group_of, http_for
from .test_reading_roles_round1_resolution import MEMBERSHIPS
from .test_review_reading_roles_round1_transactions import drawn_page
from .test_review_reading_roles_round2_signals import effective as effective
from .test_review_reading_roles_round2_signals import holds_audience


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["relation manager", "account page"])
def test_mixed_grants_hold_the_stored_group_names_at_the_membership_save(
    effective, lead, make_user, path
):
    document, version = effective
    owner = make_user("mixed-grant-editor", is_staff=True, is_superuser=True)
    reader = make_user("mixed-grant-reader", "client_services")
    retained = group_of("client_services")
    custom = Group.objects.create(name="Afternoon shift")
    becomes_role = Group.objects.create(name="Rotation readers")
    role = "account_manager"
    assert not Group.objects.filter(name=role).exists()
    assign_role(lead, document, role)

    choices = [retained, becomes_role, custom]
    # The account form and the manager's Group instances predate both renames.
    save_page = drawn_page(owner, reader, groups=[group.pk for group in choices])
    group_page = http_for(owner)
    for group, name in [(becomes_role, role), (custom, "Late shift")]:
        url = reverse("admin:auth_group_change", args=[group.pk])
        assert group_page.post(url, {"name": name, "permissions": []}).status_code == 302

    held_before_insert = []
    inserted = []
    group_table = connection.ops.quote_name(Group._meta.db_table)

    def observe(execute, sql, params, many, context):
        if sql.startswith(f"INSERT INTO {MEMBERSHIPS} "):
            inserted.append(holds_audience())
        result = execute(sql, params, many, context)
        if not inserted and f"FROM {group_table}" in sql and "FOR SHARE" in sql:
            held_before_insert.append((set(params[0]), holds_audience()))
        return result

    with connection.execute_wrapper(observe):
        if path == "account page":
            assert save_page().status_code == 302
        else:
            reader.groups.set(choices)

    if path == "account page":
        # Adapted with the round 6 resolution: the account page giving a role holds every group
        # it names (held and posted) in one reading in id order before the lock on who is asked;
        # each later reading before the membership finds only rows already held.
        named = {retained.pk, becomes_role.pk, custom.pk}
        assert held_before_insert[0] == (named, False)
        assert {becomes_role.pk, custom.pk} in [ids for ids, _audience in held_before_insert]
        assert all(ids <= named and audience for ids, audience in held_before_insert[1:])
    else:
        assert held_before_insert == [({becomes_role.pk, custom.pk}, False)]
    assert inserted == [True]
    names = {role, "Late shift", retained.name}
    assert set(reader.groups.values_list("name", flat=True)) == names
    assert ReadingRequest.objects.get(version=version, person=reader)
    (event,) = asked_events(document)
    assert event.after["roles"] == [role]
    assert event.after["people"] == [reader.pk]

    if path == "account page":
        assert event.actor_id == owner.pk
        change = AuditEvent.objects.get(
            object_type=User._meta.label_lower, object_id=str(reader.pk), action="account.updated"
        )
        assert change.before["groups"] == [retained.name]
        assert set(change.after["groups"]) == names
    else:
        assert event.actor_id == reader.pk
