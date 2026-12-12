"""Existing location choices still govern the demonstration's synthetic tickets."""

import pytest
from django.core.management import call_command

from core import demo, lab_profile
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import AuditEvent, Lab, LabContact
from desk.models import ServiceRequest
from desk.story import STORY
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory, Region
from nonconformance.models import Nonconformance
from request_forms.models import RequestTemplate
from routing import placement
from routing.models import Outcome, Rule, RuleRun
from taxonomy.models import RequestCategory
from taxonomy.services import load_presets
from teams.models import Team


@pytest.mark.django_db
@pytest.mark.parametrize("configuration", ["laboratory", "region"])
def test_demo_uses_existing_placement_and_keeps_it_on_rerun(monkeypatch, staff, configuration):
    monkeypatch.setenv("DEMO_PASSWORD", "Synthetic-Location-Examples-830")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    organization = Lab.objects.create(name=DEMO_LAB_NAME)
    admin = staff("example-location-admin", "admin")
    if configuration == "laboratory":
        destination = PerformingLaboratory.objects.create(name="West laboratory", code="WEST")
        lab_profile.save_contact(
            actor=admin,
            laboratory_id=destination.pk,
            kind="privacy",
            values={"name": "West office"},
            expected_revision=0,
            reason="West appointment",
        )
    else:
        Region.objects.create(name="West")
        destination = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
    team = Team.objects.create(name="West intake", slug="west", laboratory=destination)
    if configuration == "laboratory":
        # The demo leaves existing team memberships alone.
        team.memberships.create(user=admin)
    load_presets(actor=admin, keys=["all"])
    category = RequestCategory.objects.get(key="pickup")
    rule = placement.save(
        actor=admin,
        definition=placement.Definition(
            name="West pickups",
            category=str(category.pk),
            team=str(team.pk),
        ),
        reason="Use the existing team's queue.",
    )
    if configuration == "region":
        placement.save(
            actor=admin,
            definition=placement.Definition(
                name="Local complaints",
                category=str(RequestCategory.objects.get(key="complaint").pk),
                team=str(Team.objects.get(slug="client-services").pk),
            ),
            reason="Route complaints to the people taking calls.",
        )
    rules = dict(Rule.objects.values_list("pk", "current_id"))
    call_command("seed_demo", verbosity=0)
    assert not demo.is_sealed(organization)
    assert LabContact.objects.filter(laboratory_id=INITIAL_LABORATORY_ID).count() == 2
    if configuration == "laboratory":
        assert destination.contacts.get().name == "West office"
        assert team.memberships.get().user == admin
    tickets = ServiceRequest.objects.all()
    labels = {form.key: form.portal_label for form in RequestTemplate.objects.all()}
    subjects = {spec["subject"] or labels[spec["form"]] for spec in STORY}
    assert subjects <= set(tickets.values_list("subject", flat=True))
    pickups = tickets.filter(category=category)
    assert pickups.exists()
    assert not pickups.exclude(team=team, laboratory=destination, assignee=None).exists()
    assert RuleRun.objects.filter(rule=rule, outcome=Outcome.APPLIED).count() == pickups.count()
    created = AuditEvent.objects.filter(action="request.created")
    assert created.filter(after__assignee_id=None).count() == tickets.count()
    complaint = tickets.get(subject="Results late three times this month")
    author = complaint.complaint_review.decided_by
    assert author.username == (
        "demo_client_services" if configuration == "region" else "demo_admin"
    )
    assert Nonconformance.objects.get(source_request=complaint).raised_by == author
    ids = set(tickets.values_list("pk", flat=True))
    runs = set(RuleRun.objects.values_list("pk", flat=True))
    call_command("seed_demo", verbosity=0)
    assert set(tickets.values_list("pk", flat=True)) == ids
    assert set(RuleRun.objects.values_list("pk", flat=True)) == runs
    assert dict(Rule.objects.values_list("pk", "current_id")) == rules
