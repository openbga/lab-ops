"""The optional privacy preset, staff intake and visibility of the resulting tickets."""

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from accounts.models import User
from core import modules
from desk import selectors, services
from desk.models import Channel, EntryKind, ServiceRequest
from desk.portal_scope import portal_audience, portal_requests
from privacy.models import RequestKind
from privacy.permissions import request_kind
from request_forms.models import Audience, RequestTemplate
from request_forms.selectors import portal_templates, staff_templates
from request_forms.services import create_request_with_form, update_template
from taxonomy.models import RequestCategory
from taxonomy.services import create_category, load_presets, offered_categories, update_category
from teams.models import TeamMembership, TeamPolicy

from .conftest import definition_of

pytestmark = pytest.mark.django_db


def switch(admin, enabled):
    modules.set_enabled(
        actor=admin,
        key="privacy",
        enabled=enabled,
        expected_revision=0 if enabled else 1,
        reason="Review staff intake",
    )


@pytest.fixture
def access(admin):
    switch(admin, True)
    load_presets(actor=admin, keys=["privacy"])
    return RequestTemplate.objects.get(key="privacy-access")


def log(actor, category, **kwargs):
    return services.create_request(
        actor=actor,
        category=category,
        channel=Channel.PHONE,
        subject="Example request",
        first_entry_body="See the linked ticket.",
        first_entry_kind=EntryKind.NOTE,
        **kwargs,
    )


def filled(actor, form, **kwargs):
    return create_request_with_form(
        actor=actor,
        template=form,
        expected_definition=definition_of(form),
        values={"format": "Electronic copy"},
        first_entry_kind=EntryKind.NOTE,
        channel=Channel.PHONE,
        **kwargs,
    )


def test_optional_for_any_lab_separate_from_clinical(client, admin, portal_user, capable):
    client.force_login(admin)
    url = reverse("taxonomy:preset-load")
    assert b'value="privacy"' not in client.get(url).content
    with pytest.raises(modules.ModuleOff):
        load_presets(actor=admin, keys=["privacy"])
    switch(admin, True)
    assert b'value="privacy"' in client.get(url).content
    assert client.post(url, {"presets": ["environmental", "privacy"]}).status_code == 302
    group = RequestCategory.objects.get(key="privacy-requests")
    assert group.preset == "privacy" and group.is_restricted and not group.client_may_raise
    assert set(group.children.values_list("key", flat=True)) == {
        f"privacy-{k}" for k in RequestKind
    }
    assert not RequestCategory.objects.filter(key="privacy-request").exists()
    forms = RequestTemplate.objects.filter(preset="privacy")
    assert len(forms) == 6
    for form in forms:
        category = form.category
        assert category.parent == group and category.preset == "privacy"
        assert category.is_restricted and not category.client_may_raise
        assert not form.offered_in_portal and form.key == category.key
        assert category.is_complaint == (form.key == "privacy-complaint")
        assert form.fields.get().audience == Audience.STAFF
    assert not portal_templates(portal_user).filter(preset="privacy").exists()
    assert not offered_categories(portal=True).filter(preset="privacy").exists()
    assert staff_templates(user=capable).filter(preset="privacy").count() == 6
    assert not any(load_presets(actor=admin, keys=["privacy"]).values())
    load_presets(actor=admin, keys=["clinical"])
    assert RequestCategory.objects.get(key="privacy-request").preset == "clinical"


@pytest.mark.parametrize("collision", ["group", "category", "form"])
def test_collision_rolls_back_whole_load(admin, pickup_category, collision):
    switch(admin, True)
    if collision == "group":
        RequestCategory.objects.create(key="existing", name="Privacy requests")
    elif collision == "category":
        RequestCategory.objects.create(
            key="privacy-access", name="Existing", parent=pickup_category.parent
        )
    else:
        RequestTemplate.objects.create(
            key="privacy-access", name="Existing", category=pickup_category
        )
    with pytest.raises(ValidationError, match="conflict"):
        load_presets(actor=admin, keys=["privacy"])
    assert not RequestCategory.objects.filter(preset__gt="").exists()
    assert not RequestTemplate.objects.filter(preset__gt="").exists()


def test_group_category_and_template_protections(admin, access):
    pickup_category = RequestCategory.objects.get(key="pickup")
    category = access.category
    with pytest.raises(ValidationError):
        create_category(actor=admin, parent=category.parent, key="extra", name="Extra")
    for data in (
        {"is_restricted": False},
        {"client_may_raise": True},
        {"parent": pickup_category.parent},
        {"parent": None},
    ):
        with pytest.raises(ValidationError):
            update_category(
                actor=admin, category_id=category.pk, expected_revision=1, reason="Test", **data
            )
    for data in ({"offered_in_portal": True}, {"category": pickup_category}):
        with pytest.raises(ValidationError):
            update_template(
                actor=admin,
                template_id=access.pk,
                expected_revision=access.revision,
                reason="Test",
                **data,
            )
    update_category(
        actor=admin,
        category_id=category.pk,
        expected_revision=1,
        reason="Local terminology",
        name="Access inquiry",
    )
    load_presets(actor=admin, keys=["privacy"])
    category.refresh_from_db()
    assert category.name == "Access inquiry"


def test_only_ordinary_authorized_staff_can_log_and_open(
    client, admin, capable, agent, access, portal_user, clinic
):
    for user in (admin, portal_user):
        with pytest.raises(PermissionDenied):
            filled(user, access)
    with pytest.raises(PermissionDenied):
        log(admin, access.category)
    client.force_login(admin)
    url = reverse("desk:category-guidance")
    assert b"Access requested" not in client.get(url, {"category": access.category_id}).content
    client.force_login(capable)
    assert b"Access requested" in client.get(url, {"category": access.category_id}).content
    ticket = filled(capable, access, client=clinic)
    assert request_kind(ticket) == "access"
    assert not portal_requests(portal_user).filter(pk=ticket.pk).exists()
    assert not portal_audience(ticket).exists()
    assert ticket in selectors.staff_requests(capable)
    for scope in (selectors.staff_requests, selectors.openable_requests, selectors.review_requests):
        assert ticket not in scope(admin)
    # Even a reviewer or emergency opener with a grant needs ordinary team access.
    agent.user_permissions.add(*capable.user_permissions.all())
    agent.user_permissions.add(Permission.objects.get(codename="use_emergency_access"))
    assert ticket not in selectors.emergency_requests(agent)
    assert ticket not in selectors.review_requests(agent)
    with pytest.raises(ValidationError):
        log(agent, access.category)
    assert ServiceRequest.objects.count() == 1
    TeamMembership.objects.create(user=agent, team=ticket.team)
    assert ticket in selectors.staff_requests(agent)
    owners = User.objects.filter(selectors.reads_client_ticket(clinic.pk))
    assert agent in owners and admin not in owners
    agent.user_permissions.clear()
    assert ticket not in selectors.staff_requests(agent)


def test_switch_off_blocks_new_intake_and_keeps_scope(client, admin, capable, access):
    ticket = filled(capable, access)
    switch(admin, False)
    assert access.category not in offered_categories(user=capable)
    assert access not in staff_templates(user=capable)
    client.force_login(capable)
    assert (
        b"Access requested"
        not in client.get(
            reverse("desk:category-guidance"), {"category": access.category_id}
        ).content
    )
    with pytest.raises(modules.ModuleOff):
        filled(capable, access)
    with pytest.raises(modules.ModuleOff):
        log(capable, access.category)
    assert ticket in selectors.staff_requests(capable)
    assert ticket not in selectors.staff_requests(admin)
    assert ServiceRequest.objects.count() == 1


def test_tickets_stay_in_their_original_privacy_category(capable, access):
    pickup_category = RequestCategory.objects.get(key="pickup")
    private = log(capable, access.category)
    regular = log(capable, pickup_category)
    other = RequestCategory.objects.get(key="privacy-restriction")
    for ticket, category in ((private, pickup_category), (private, other), (regular, other)):
        with pytest.raises(ValidationError, match="cannot move"):
            services.update_properties(
                actor=capable,
                request=ticket,
                expected_revision=ticket.revision,
                priority=ticket.priority,
                category=category,
            )


def test_privacy_approvers_and_task_assignees_also_need_the_grant(
    admin, agent, capable, access, clinic
):
    from approvals import eligibility, notices
    from approvals.tests.test_runtime import asked, step, waiting
    from decision_tables.approvers import eligible_users
    from ticket_tasks.selectors import members

    step(access, 1, agent, admin)
    team = access.category.default_team
    for user in (admin, agent):
        TeamMembership.objects.create(user=user, team=team)
    agent.groups.get(name="client_services").permissions.add(*capable.user_permissions.all())
    ticket = filled(capable, access, client=clinic)
    attempt = waiting(ticket)
    assert asked(attempt) == [agent.pk]
    assert not eligibility.can_decide(admin, attempt)
    assert admin not in eligible_users(access)
    assert admin not in notices._supervisors(ticket)
    assert capable in notices._supervisors(ticket)
    assert list(members(team.pk, ticket=ticket)) == [agent]
    with pytest.raises(ValidationError):
        services.assign(
            actor=capable,
            request=ticket,
            expected_revision=ticket.revision,
            team=team,
            assignee=admin,
        )


def test_team_access_and_pending_work_never_replace_a_privacy_grant(
    admin, agent, capable, access, clinic
):
    from approvals import eligibility
    from approvals.tests.test_runtime import step, waiting
    from ticket_tasks.forms import AddForm
    from ticket_tasks.selectors import members

    TeamPolicy.objects.create(is_enabled=True)
    team = access.category.default_team
    membership = TeamMembership.objects.create(user=agent, team=team)
    agent.user_permissions.add(
        *capable.user_permissions.all(),
        Permission.objects.get(codename="access_all_teams"),
        Permission.objects.get(codename="use_emergency_access"),
    )
    step(access, 1, agent)
    ticket = filled(capable, access, client=clinic)
    attempt = waiting(ticket)
    owners = User.objects.filter(selectors.reads_client_ticket(clinic.pk))
    recipients = members(team.pk, ticket=ticket)
    choice = f"{team.pk}:{agent.pk}"

    def check_access(allowed):
        for scope in (
            selectors.staff_requests,
            selectors.openable_requests,
            selectors.review_requests,
        ):
            assert scope(agent).filter(pk=ticket.pk).exists() is allowed
        assert eligibility.can_decide(agent, attempt) is allowed
        assert owners.filter(pk=agent.pk).exists() is allowed
        assert recipients.filter(pk=agent.pk).exists() is allowed
        assert AddForm(ticket=ticket).fields["assign_to"].valid_value(choice) is allowed

    check_access(True)
    agent.user_permissions.remove(*capable.user_permissions.all())
    check_access(False)
    agent.user_permissions.add(*capable.user_permissions.all())
    membership.delete()
    check_access(False)
    assert not selectors.emergency_requests(agent).filter(pk=ticket.pk).exists()


def test_staff_page_accepts_permitted_choice_and_refuses_replay(client, admin, capable, access):
    from request_forms.tests.test_staff_integration import intake

    data = {"field-format": "Electronic copy", "request_form": access.pk}
    client.force_login(admin)
    assert intake(client, access.category, **data).status_code == 200
    assert not ServiceRequest.objects.exists()
    client.force_login(capable)
    assert intake(client, access.category, **data).status_code == 302
    ticket = ServiceRequest.objects.get()
    assert ticket.category_id == access.category_id
    assert client.get(reverse("desk:request-properties", args=[ticket.pk])).status_code == 200
    switch(admin, False)
    assert intake(client, access.category, **data).status_code == 200
    assert ServiceRequest.objects.count() == 1
