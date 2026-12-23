"""The same typed condition on a prepared intake, a saved ticket and a sample."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from clients.models import Client, ClientSite
from desk.models import ServiceRequest
from request_forms import definition
from request_forms.models import (
    Catalog,
    CatalogItem,
    FieldKind,
    FieldValue,
    FilledForm,
    RequestTemplate,
    TemplateField,
)
from request_forms.services import validate_values
from routing.conditions import (
    MAX_TESTS,
    MAX_VALUES,
    Field,
    describe_conditions,
    load_catalog,
    matches,
    may_match_restricted,
    test_fields,
    validate_conditions,
)
from routing.facts import sample_facts, ticket_facts
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership


def check(field, value, op="eq"):
    return {"field": field, "op": op, "value": value}


@pytest.fixture
def example(client_org, portal_user, staff):
    group = RequestCategory.objects.create(name="Orders", key="orders")
    category = RequestCategory.objects.create(name="Supplies", key="supplies", parent=group)
    team = Team.objects.create(name="Materials", slug="materials")
    member = staff("member", "technical")
    TeamMembership.objects.create(team=team, user=member)
    client_org.parent = Client.objects.create(name="Example network")
    client_org.state, client_org.organization_type = "NJ", "research"
    client_org.save()
    site = ClientSite.objects.create(client=client_org, name="Annex", kind="office", state="NY")
    template = RequestTemplate.objects.create(name="Supply order", key="order", category=category)
    catalog = Catalog.objects.create(name="Containers", key="containers")
    item = CatalogItem.objects.create(catalog=catalog, name="Box", code="BX")
    attrs = {
        "line": (FieldKind.CHOICE, {"choices": ["North", "South"]}),
        "options": (FieldKind.MULTIPLE_CHOICE, {"choices": ["A", "B", "C"]}),
        "size": (FieldKind.NUMBER, {"whole_number": False}),
        "urgent": (FieldKind.YES_NO, {}),
        "agreed": (FieldKind.CONFIRMATION, {}),
        "items": (FieldKind.ITEMS, {"catalog": catalog}),
        "protected": (
            FieldKind.CHOICE,
            {"holds_patient_information": True, "choices": ["Private", "Other"]},
        ),
        "text": (FieldKind.SHORT_TEXT, {}),
        "memo": (FieldKind.LONG_TEXT, {}),
        "date": (FieldKind.DATE, {}),
        "time": (FieldKind.TIME, {}),
        "timestamp": (FieldKind.DATETIME, {}),
        "heading": (FieldKind.HEADING, {}),
    }
    fields = {
        key: TemplateField.objects.create(
            template=template, label=key.title(), key=key, kind=kind, **options
        )
        for key, (kind, options) in attrs.items()
    }
    ticket = ServiceRequest(
        client=client_org,
        site=site,
        category=category,
        channel="portal",
        priority="high",
        team=team,
        created_by=portal_user(client_org),
        subject="Unrelated ticket text",
    )
    values = {
        "line": "North",
        "options": ["A", "B"],
        "size": Decimal("9912345678.1234"),
        "urgent": "no",
        "agreed": True,
        "items": {item.pk: 2},
        "protected": "Private",
        "text": "Free text",
        "memo": "More free text",
        "date": "2026-11-11",
    }
    defn = definition.read(template, for_write=True)
    rows, _ = validate_values(defn, ticket.created_by, values)
    return SimpleNamespace(
        ticket=ticket,
        template=template,
        item=item,
        member=member,
        values=values,
        defn=defn,
        rows=rows,
        fields=fields,
        key={k: f"answer.{v.pk}" for k, v in fields.items()},
    )


def _store(example):
    ticket, template = example.ticket, example.template
    ticket.save()
    filled = FilledForm.objects.create(
        request=ticket,
        template=template,
        template_name=template.name,
        template_key=template.key,
        created_by=ticket.created_by,
    )
    for field, value in example.rows:
        if value is not None:
            FieldValue.objects.create(
                filled_form=filled,
                field=field,
                key=field.key,
                label=field.label,
                kind=field.kind,
                value=value,
                entered_by=ticket.created_by,
                audience=field.audience,
                position=0,
                holds_patient_information=field.holds_patient_information,
            )
    return filled


def test_intake_stored_and_sample_match_the_same_fields(example, django_assert_num_queries):
    ex, t, k = example, example.ticket, example.key
    with django_assert_num_queries(7):
        catalog = load_catalog()
    sample = {
        "category": str(t.category_id),
        "group": str(t.category.parent_id),
        "priority": "high",
        "channel": "portal",
        "client": str(t.client_id),
        "client_type": "research",
        "client_parent": str(t.client.parent_id),
        "client_state": "NJ",
        "site": str(t.site_id),
        "site_kind": "office",
        "site_state": "NY",
        "form": str(ex.template.pk),
        k["line"]: "North",
        k["options"]: ["A", "B"],
        k["size"]: "9912345678.1234",
        k["urgent"]: "no",
        k["agreed"]: "yes",
        k["items"]: [str(ex.item.pk)],
    }
    assert set(catalog) == set(sample)
    with django_assert_num_queries(0):
        prepared = ticket_facts(t, template=ex.defn, values=ex.values)
        assert prepared == ticket_facts(t, template=ex.defn, values=ex.rows)
        preview = sample_facts(sample, catalog)
    assert prepared == ticket_facts(t, template=ex.template, values=ex.values)
    with pytest.raises(ValidationError):
        ticket_facts(t, template=ex.defn, values={"items": {ex.item.pk + 1: 1}})
    _store(ex)
    with django_assert_num_queries(2):
        persisted = ticket_facts(t)
    assert persisted == prepared
    assert {k: persisted[k] for k in sample} == dict(preview)
    assert persisted[k["urgent"]] is False
    assert persisted[k["size"]] == Decimal("9912345678.1234")
    assert persisted[k["items"]] == frozenset({str(ex.item.pk)})
    assert set(persisted) == set(sample) | {"team", "status", "laboratory"}
    with pytest.raises(TypeError):
        persisted["priority"] = "low"
    with pytest.raises(TypeError):
        persisted.kinds[k["line"]] = "number"
    tests = [
        check(key, value[0] if isinstance(value, list) else value) for key, value in sample.items()
    ]
    tests.append(
        {"any": [check(k["size"], "9912345678.1235", "gte"), check(k["options"], ["B", "C"], "in")]}
    )
    with django_assert_num_queries(0):
        for _ in range(100):
            rule = validate_conditions({"all": tests}, catalog)
            assert test_fields(rule) == sample.keys()
            assert all(matches(rule, facts) for facts in (preview, prepared, persisted))
            description = describe_conditions(rule, catalog)
    assert "Box (BX)" in description and "Orders · Supplies" in description
    assert "Private" not in description
    assert not matches({"all": [check(k["size"], "9912345678.1235", "gte")]}, persisted)
    assert matches({"all": [check(k["size"], "9912345678.1234", "lte")]}, persisted)


def test_patient_flags_and_changed_kind_erase_both_sides_of_change(example):
    ex, k = example, example.key
    _store(ex)
    catalog = load_catalog(changes=True)
    rule = validate_conditions({"all": [check(k["line"], "North")]}, catalog)
    before = ticket_facts(ex.ticket)
    assert matches(rule, before)
    # A current mark over a previously visible row. Also exercise the converse, which
    # normal field editing refuses, to prove the capture mark is independently checked.
    TemplateField.objects.filter(pk=ex.fields["line"].pk).update(holds_patient_information=True)
    TemplateField.objects.filter(pk=ex.fields["protected"].pk).update(
        holds_patient_information=False
    )
    TemplateField.objects.filter(pk=ex.fields["size"].pk).update(kind=FieldKind.CHOICE)
    after = ticket_facts(ex.ticket, previous=before)
    for key in ("line", "protected", "size"):
        assert k[key] not in after.kinds
        assert all(prefix + k[key] not in after for prefix in ("", "from.", "to."))
    current = load_catalog(changes=True)
    assert not matches(rule, after)
    assert describe_conditions(rule, current) == "Unavailable condition"
    with pytest.raises(ValidationError):
        validate_conditions(rule, current)
    with pytest.raises(ValidationError):
        sample_facts({k["line"]: "North"}, current)


def test_type_changes_never_reinterpret_an_old_answer_condition(example):
    key = example.key["line"]
    rule = validate_conditions({"all": [check(key, "North")]}, load_catalog())
    assert rule["all"][0]["kind"] == "choice"
    TemplateField.objects.filter(pk=example.fields["line"].pk).update(
        kind=FieldKind.MULTIPLE_CHOICE
    )
    catalog = load_catalog()
    with pytest.raises(ValidationError):
        validate_conditions(rule, catalog)
    assert not matches(rule, sample_facts({key: ["North"]}, catalog))


def test_rule_catalog_excludes_scheduled_and_rule_accounts_even_if_added_to_the_team(
    example, staff
):
    from jobs.models import JobSettings

    automated = [staff("scheduler", "technical"), staff("rules", "technical")]
    JobSettings.objects.create(system_account=automated[0], rule_account=automated[1])
    for account in automated:
        TeamMembership.objects.create(team=example.ticket.team, user=account)
    catalog = load_catalog(changes=True)
    assert catalog["assignee"].choices == ((str(example.member.pk), example.member.username),)


def test_change_pairs_only_for_actual_changes_including_clears(example, django_assert_num_queries):
    t, k = example.ticket, example.key
    filled = _store(example)
    before = ticket_facts(t)
    old = filled.values.get(field=example.fields["urgent"])
    FieldValue.objects.filter(pk=old.pk).update(superseded_at=timezone.now())
    FieldValue.objects.create(
        filled_form=filled,
        field=old.field,
        key=old.key,
        kind=old.kind,
        label=old.label,
        entered_by=example.member,
        value=None,
        replaces=old,
        reason="No longer needed",
        audience=old.audience,
        position=old.position,
        holds_patient_information=False,
    )
    t.status, t.priority, t.assignee = "waiting_client", "low", example.member
    t.save()
    # Two extra statements for changes (teams and eligible assignees).
    with django_assert_num_queries(9):
        catalog = load_catalog(changes=True)
    after = ticket_facts(t, previous=before)
    sample = sample_facts(
        {
            "from.status": "open",
            "to.status": "waiting_client",
            "from.priority": "high",
            "to.priority": "low",
            "to.assignee": str(example.member.pk),
            f"from.{k['urgent']}": "no",
        },
        catalog,
    )
    rule = validate_conditions(
        {
            "all": [
                check("from.assignee", "", "empty"),
                check("to.assignee", str(example.member.pk)),
                check("from.status", "open"),
                check("to.status", "waiting_client"),
                check("from.priority", "high"),
                check("priority", "low"),
                check(f"from.{k['urgent']}", "no"),
                check(f"to.{k['urgent']}", "", "empty"),
            ]
        },
        catalog,
    )
    assert matches(rule, after) and matches(rule, sample)
    assert not matches(rule, before)
    assert "from.team" not in after and "to.category" not in after
    assert not matches(rule, ticket_facts(t, previous=after))
    with pytest.raises(ValidationError):
        sample_facts({"to.priority": "low", "priority": "high"}, catalog)


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {"all": [], "any": []},
        {"any": []},
        {"all": [{"all": []}]},
        {"all": [{"any": [{"all": [check("priority", "low")]}]}]},
        {"all": [check("priority", "low")] * (MAX_TESTS + 1)},
        {"all": [check("priority", ["low"] * (MAX_VALUES + 1), "in")]},
        {"all": [check("priority", [], "in")]},
        {"all": [check("priority", "low", "gte")]},
        {"all": [check("priority", "urgent", "script")]},
        {"all": [check("priority", "other")]},
        {"all": [check("priority", "low") | {"expression": "anything"}]},
        {"all": [check("priority", None)]},
        {"all": [check([], "low")]},
        {"all": [check("priority", "low", {})]},
        {"all": [check("answer.1", "1") | {"kind": []}]},
        {"all": [check("to.channel", "portal")]},
        {"all": [check("priority", "", "empty")]},
        *[
            {"all": [check(key, "Secret")]}
            for key in (
                "country",
                "region",
                "performing_laboratory",
                "subject",
                "client__notes",
                "answer.x",
            )
        ],
        *[
            {"all": [check("answer.1", raw)]}
            for raw in (
                1.25,
                True,
                "NaN",
                "Infinity",
                "1e99",
                "1.23456",
                "100000000000000",
                "1_000",
            )
        ],
    ],
)
def test_unsupported_or_ambiguous_conditions_are_refused(data):
    catalog = {
        "priority": Field("Priority", (("low", "Low"),)),
        "answer.1": Field("Size", kind=FieldKind.NUMBER),
    }
    with pytest.raises(ValidationError) as error:
        validate_conditions(data, catalog)
    assert "Secret" not in str(error.value)
    assert not matches(data, sample_facts({}, catalog))


def test_restricted_warning_checks_category_and_group_but_allows_unknowns():
    restricted = [(1, 10), (2, 20)]
    assert matches({"all": []}, sample_facts({}, {}))
    assert may_match_restricted({"all": []}, restricted)
    assert not may_match_restricted({"all": []}, [])
    assert not may_match_restricted(
        {"all": [check("category", "1"), check("group", "20")]}, restricted
    )
    assert may_match_restricted(
        {
            "any": [
                check("category", "3"),
                {"all": [check("group", ["20", "30"], "in"), check("priority", "urgent")]},
            ]
        },
        restricted,
    )
    assert may_match_restricted({"all": [check("from.category", "3")]}, restricted)


def test_new_dimensions_are_opt_in_and_use_the_same_engine(db):
    catalog = load_catalog()
    rule = {"all": [check("country", "CA"), check("region", "7")]}
    with pytest.raises(ValidationError):
        validate_conditions(rule, catalog)
    with pytest.raises(ValidationError):
        sample_facts({"region": "7"}, catalog)
    # A single laboratory without regions does not offer these fields.
    extended = {
        **catalog,
        "country": Field("Country", (("CA", "Canada"),)),
        "region": Field("Region", (("7", "Example region"),)),
    }
    validated = validate_conditions(rule, extended)
    facts = sample_facts({"country": "CA", "region": "7"}, extended)
    assert matches(validated, facts)
    assert "Example region" in describe_conditions(validated, extended)


def test_no_form_or_client_and_assignment_appears_then_disappears(
    example, django_assert_num_queries
):
    ticket = example.ticket
    ticket.client, ticket.site, ticket.channel = None, None, "internal"
    ticket.created_by = example.member
    ticket.save()
    with django_assert_num_queries(1):
        first = ticket_facts(ticket)
    assert set(first) == {
        "category",
        "group",
        "priority",
        "channel",
        "team",
        "status",
        "laboratory",
    }
    ticket.assignee = example.member
    ticket.save()
    second = ticket_facts(ticket, previous=first)
    ticket.assignee = None
    ticket.save()
    third = ticket_facts(ticket, previous=second)
    assert second["from.assignee"] is None
    assert second["to.assignee"] == third["from.assignee"] == str(example.member.pk)
    assert third["to.assignee"] is None
    assert not {key for key in third if key.startswith(("from.", "to."))} - {
        "from.assignee",
        "to.assignee",
    }


def test_evaluator_does_not_read_raw_dictionaries():
    with pytest.raises(TypeError):
        matches({"all": [check("subject", "Example")]}, {"subject": "Example"})


def test_condition_lists_distinguish_punctuation_in_choice_labels():
    catalog = {
        "client": Field(
            "Organization",
            (
                ("1", "North, South"),
                ("2", "North"),
                ("3", "South"),
                ("4", 'Lab "A"'),
            ),
        )
    }

    def describe(*codes):
        return describe_conditions({"all": [check("client", list(codes), "in")]}, catalog)

    assert describe("1") == 'Organization is one of "North, South"'
    assert describe("2", "3") == "Organization is one of North, South"
    assert describe("1", "4") == 'Organization is one of "North, South", "Lab ""A"""'
    assert describe("1", "5") == "Unavailable condition"
    assert (
        describe_conditions({"all": [check("client", "1")]}, catalog)
        == "Organization is North, South"
    )
