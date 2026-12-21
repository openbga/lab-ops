"""A directory grant limits configuration and samples, never a published rule's execution."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from clients.models import Client, ClientSite
from decision_tables import services as tables
from decision_tables.models import DecisionTableVersion
from desk.models import ServiceRequest
from locations.models import RegionCountry
from region_access.services import add_grant, set_policy
from routing import engine, services
from routing.conditions import matches
from routing.facts import sample_facts, ticket_facts
from routing.fields import load_catalog
from routing.models import Outcome, Rule
from taxonomy.models import RequestCategory


def _scope(network):
    add_grant(
        actor=network.admin,
        user_id=network.admin.pk,
        region_id=network.regions["NORTH"].pk,
        reason="Cover northern clients.",
    )
    set_policy(
        actor=network.admin, is_enabled=True, expected_revision=1, reason="Divide the directory."
    )


def _configure(actor, conditions):
    return dict(
        actor=actor,
        name="Desk coverage",
        conditions=conditions,
        priority="urgent",
        reason="Cover calls.",
    )


def _preview(actor, content, table_id=None):
    data = dict(actor=actor, name="Dispatch", content=content, table_id=table_id)
    preview = tables.preview_import(**data)
    return dict(
        **data,
        expected_version=preview.expected_version,
        digest=preview.digest,
        reason="Review dispatch.",
    )


def _ticket(network, site):
    group = RequestCategory.objects.create(name="Orders", key="orders")
    category = RequestCategory.objects.create(name="Supply", key="supply", parent=group)
    return ServiceRequest(
        client=site.client,
        site=site,
        category=category,
        channel="phone",
        subject="Supply",
        team=network.teams["SOUTH"],
        created_by=network.admin,
        country=site.country,
        region=network.regions["SOUTH"],
    )


def test_trial_rules_and_csv_use_the_ticket_country_and_captured_region(regional_network, client):
    network = regional_network
    actor = network.admin
    org = Client.objects.create(name="Training center", country="CA", state="NY")
    site = ClientSite.objects.create(client=org, name="Annex", country="AU", state="WA")
    ticket = _ticket(network, site)
    region = str(ticket.region_id)
    laboratory = str(network.laboratories["SOUTH"].pk)
    inputs = {"country": "AU", "region": region, "laboratory": laboratory}
    conditions = {
        "all": [{"field": key, "op": "eq", "value": code} for key, code in inputs.items()]
    }
    rule = services.create_rule(**_configure(actor, conditions))
    version = tables.import_table(
        **_preview(
            actor,
            f"country,region,laboratory,set_priority\nAU,{region},{laboratory},urgent\n".encode(),
        )
    )
    client.force_login(actor)
    assert b"Placement rules" in client.get(reverse("routing:rule-list")).content
    page = client.post(
        reverse("routing:rule-try"), {"event": "created", "country": "AU", "laboratory": laboratory}
    )
    assert page.context["decision"].priority == "urgent"
    assert "chosen_team" not in page.context["form"].fields
    prepared = ticket_facts(ticket)
    ticket.save()
    RegionCountry.objects.filter(country="AU").update(region=network.regions["NORTH"])
    saved = ticket_facts(ticket)
    assert prepared == saved
    assert saved["laboratory"] == laboratory
    assert "client_state" not in saved and "site_state" not in saved
    for facts in (prepared, saved, sample_facts(inputs, load_catalog(actor=actor))):
        assert matches(rule.current.conditions, facts)
        assert tables.lookup(version, facts).priority == "urgent"
    assert (
        client.post(reverse("routing:rule-try"), {"event": "created", **inputs})
        .context["decision"]
        .priority
        == "urgent"
    )
    # The state code is independent of the ticket country and follows each live address.
    Client.objects.filter(pk=org.pk).update(country="US")
    ClientSite.objects.filter(pk=site.pk).update(country="")
    current = ticket_facts(ticket)
    assert (current["country"], current["region"]) == ("AU", region)
    assert (current["client_state"], current["site_state"]) == ("NY", "WA")


def test_trial_checks_team_laboratory_when_the_current_team_is_given(regional_network, client):
    actor = regional_network.admin
    client.force_login(actor)
    services.create_rule(
        **_configure(actor, {"all": []}), event="status", team=regional_network.teams["SOUTH"]
    )
    url = reverse("routing:rule-try")
    page = client.post(url, {"event": "status", "team": regional_network.teams["NORTH"].pk})
    assert page.context["decision"].steps[0].outcome == Outcome.REVIEW
    assert page.context["decision"].team == regional_network.teams["NORTH"]
    page = client.post(url, {"event": "status"})
    assert page.context["decision"].steps[0].outcome == Outcome.APPLIED
    assert b"the trial skips the check" in page.content
    # A ticket keeps its recorded laboratory even if the team has since moved.
    page = client.post(
        url, {"event": "status", "laboratory": regional_network.laboratories["NORTH"].pk}
    )
    assert page.context["decision"].steps[0].outcome == Outcome.REVIEW
    page = client.post(
        url,
        {
            "event": "status",
            "team": regional_network.teams["NORTH"].pk,
            "laboratory": regional_network.laboratories["SOUTH"].pk,
        },
    )
    assert page.context["decision"].steps[0].outcome == Outcome.APPLIED


@pytest.mark.parametrize("key", ["client", "client_parent", "site"])
def test_directory_changes_block_samples_edits_and_current_or_past_exports(
    regional_network, client, key
):
    actor = regional_network.admin
    local = Client.objects.create(name="Local training", country="CA")
    remote = Client.objects.create(pk=7310005, name="Remote training", country="AU")
    annex = ClientSite.objects.create(pk=8310006, client=remote, name="Hidden annex", country="AU")
    branch = ClientSite.objects.create(client=local, name="Local branch", country="US")
    hidden = str(annex.pk if key == "site" else remote.pk)
    shown = str(branch.pk if key == "site" else local.pk)
    tests = {"all": [{"any": [{"field": key, "op": "in", "value": [shown, hidden]}]}]}
    rule = services.create_rule(**_configure(actor, tests))
    sample = sample_facts({key: hidden}, load_catalog(actor=actor))
    content = f"{key},set_priority\n{shown},high\n{hidden},low\n".encode()
    original = tables.import_table(**_preview(actor, content))
    replacement = _preview(actor, b"channel,set_priority\nphone,high\n", original.table_id)
    client.force_login(actor)
    edit = reverse("routing:rule-change", args=[rule.pk])
    assert b"Remote training" in client.get(edit).content
    _scope(regional_network)
    assert load_catalog()[key].choices == ()
    assert {value for value, _ in load_catalog(actor=actor)[key].choices} == {shown}
    assert matches(rule.current.conditions, sample)
    assert tables.lookup(original, sample).priority == "low"
    with pytest.raises(ValidationError):
        engine.try_rules(actor=actor, facts=sample)
    with pytest.raises(ValidationError):
        services.create_rule(**_configure(actor, tests))
    with pytest.raises(PermissionDenied):
        services.change_rule(rule=rule, expected_revision=1, **_configure(actor, {"all": []}))
    assert client.get(edit).status_code == 404
    assert client.post(edit, {"expected_revision": 1}).status_code == 404
    assert rule.revisions.count() == 1
    assert Rule.objects.count() == 1
    assert b"Unavailable condition" in client.get(reverse("routing:rule-list")).content
    detail = client.get(reverse("routing:rule-detail", args=[rule.pk]))
    assert b"Unavailable condition" in detail.content
    assert edit.encode() not in detail.content
    assert b"Remote training" not in detail.content
    assert b"Hidden annex" not in detail.content
    lookup = "rule-sites" if key == "site" else "active-clients"
    results = client.get(reverse("lookup", args=[lookup])).json()["results"]
    assert [item["value"] for item in results] == [shown]
    codes = client.get(reverse("decision_tables:column-reference", args=[key]))
    assert [code for code, _ in codes.context["page_obj"]] == [shown]
    invalid = client.post(reverse("routing:rule-try"), {"event": "created", key: hidden})
    assert invalid.context["form"].errors.keys() == {key}
    assert hidden.encode() not in invalid.content
    draft = {
        "event": "created",
        "name": "Dispatch",
        "reason": "Cover calls",
        "priority": "high",
        "counts": "1",
        "group0": "all",
        "t0_0_field": key,
        "t0_0_previous": key,
        "t0_0_op": "in",
        "t0_0_value": [shown, hidden],
        "preview": "1",
    }
    invalid = client.post(reverse("routing:rule-create"), draft)
    assert invalid.context["form"].errors.keys() == {"t0_0_value"}
    assert hidden.encode() not in invalid.content
    check = reverse("routing:rule-check")
    assert "error" in client.post(check, draft).json()
    compact = draft.copy()
    compact["t0_0_values"] = json.dumps(compact.pop("t0_0_value"))
    invalid = client.post(reverse("routing:rule-create"), compact)
    assert invalid.context["form"].errors.keys() == {"t0_0_value"}
    assert hidden.encode() not in invalid.content
    assert "error" in client.post(check, compact).json()
    sample = {**draft, "t0_0_value": [shown], f"sample-{key}": hidden}
    assert "error" in client.post(check, sample).json()
    sample[f"sample-{key}"] = shown
    assert client.post(check, sample).json()["matched"]
    with pytest.raises(PermissionDenied):
        tables.import_table(**replacement)
    with pytest.raises(PermissionDenied):
        tables.export_version(actor=actor, version_id=original.pk)
    table = reverse("decision_tables:table-detail", args=[original.table_id])
    export = reverse("decision_tables:version-export", args=[original.table_id, 1])
    replace = reverse("decision_tables:table-import", args=[original.table_id])
    page = client.get(table)
    assert export.encode() not in page.content
    assert replace.encode() not in page.content
    assert client.get(export).status_code == client.get(replace).status_code == 404
    with pytest.raises(PermissionDenied):
        _preview(actor, content, original.table_id)
    add_grant(
        actor=actor,
        user_id=actor.pk,
        region_id=regional_network.regions["SOUTH"].pk,
        reason="Extend coverage.",
    )
    assert b"Remote training" in client.get(edit).content
    assert client.get(export).status_code == 200
    rule = services.change_rule(rule=rule, expected_revision=1, **_configure(actor, {"all": []}))
    newer = tables.import_table(**replacement)
    Client.objects.filter(pk=remote.pk).update(country="DE")
    ClientSite.objects.filter(pk=annex.pk).update(country="DE")
    page = client.get(table)
    assert export.encode() not in page.content
    assert replace.encode() in page.content
    assert client.get(export).status_code == 404
    assert tables.export_version(actor=actor, version_id=newer.pk)
    assert DecisionTableVersion.objects.count() == 2
    detail = client.get(reverse("routing:rule-detail", args=[rule.pk]))
    assert b"Unavailable condition" in detail.content
    assert b"Remote training" not in detail.content
    assert edit.encode() in detail.content


def test_csv_confirmation_rechecks_directory_even_for_new_tables(regional_network, client):
    actor = regional_network.admin
    remote = Client.objects.create(name="Outside office", country="AU")
    client.force_login(actor)
    create = reverse("decision_tables:table-create")
    content = f"client,set_priority\n{remote.pk},high\n".encode()
    preview = client.post(
        create, {"file": SimpleUploadedFile("dispatch.csv", content), "name": "Dispatch"}
    )
    token = preview.context["confirm"]["token"].value()
    _scope(regional_network)
    rejected = client.post(
        create, {"step": "confirm", "token": token, "name": "Dispatch", "reason": "Review."}
    )
    assert b"Row 2, client" in rejected.content
    assert not DecisionTableVersion.objects.exists()
    with pytest.raises(ValidationError, match="Row 2, client"):
        _preview(actor, content)
