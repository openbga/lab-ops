"""Specificity-ordered intake rules, published into the ordinary ticket rule engine.

The editor permits a short conjunction and one destination. The engine still decides
both trials and live intake, and keeps the exact revision it evaluated. Precedence
is materialized at publication so a desk save never loads the setup directory.
"""

from collections import defaultdict
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from accounts.roles import require_role
from core.countries import COUNTRIES
from locations.models import Region, RegionCountry, locations_enabled
from request_forms.models import CHOICE_KINDS, TemplateField
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team

from . import engine, services
from .conditions import validate_conditions
from .facts import sample_facts
from .fields import Field
from .models import Event, Operation, Rule


@dataclass(frozen=True, slots=True)
class Directory:
    catalog: dict[str, Field]
    teams: dict[str, Team]
    parents: dict[str, str]
    answer_categories: dict[str, str]
    regions: dict[str, str]
    categories: dict[str, RequestCategory]
    field_keys: dict[str, str]


def directory(actor):
    """Only the active placement dimensions. No client, account or contact directory."""
    current = User.objects.filter(pk=getattr(actor, "pk", None)).first()
    if not current:
        raise PermissionDenied
    require_role(current, "admin")
    if not locations_enabled():
        raise PermissionDenied
    all_categories = list(RequestCategory.objects.filter(is_active=True))
    groups = {str(c.pk): c.name for c in all_categories if not c.parent_id}
    categories = {str(c.pk): c for c in all_categories if str(c.parent_id) in groups}
    parents = {key: str(c.parent_id) for key, c in categories.items()}
    regions = Region.objects.filter(is_active=True)
    catalog = {
        "country": Field("Country", COUNTRIES),
        "region": Field("Region", tuple((str(r.pk), r.name) for r in regions)),
        "group": Field("Category group", tuple(groups.items())),
        "category": Field(
            "Category",
            tuple((pk, f"{groups[parents[pk]]} · {c.name}") for pk, c in categories.items()),
        ),
    }
    fields = (
        TemplateField.objects.filter(
            template__is_active=True,
            template__category_id__in=categories,
            is_active=True,
            holds_patient_information=False,
            kind__in=CHOICE_KINDS,
        )
        .select_related("template")
        .order_by("template__name", "position", "pk")
    )
    field_keys, answer_categories = {}, {}
    for item in fields:
        key = f"answer.{item.pk}"
        answer_categories[key] = str(item.template.category_id)
        field_keys[f"{item.template.key}.{item.key}"] = key
        catalog[key] = Field(
            f"{item.template.name} · {item.label}",
            tuple((choice, choice) for choice in item.choices),
            item.kind,
        )
    teams = Team.objects.filter(is_active=True, laboratory__is_active=True).select_related(
        "laboratory"
    )
    countries = RegionCountry.objects.filter(region__is_active=True)
    return Directory(
        catalog=catalog,
        teams={str(team.pk): team for team in teams},
        parents=parents,
        answer_categories=answer_categories,
        regions={c.country: str(c.region_id) for c in countries},
        categories=categories,
        field_keys=field_keys,
    )


@dataclass(frozen=True, slots=True)
class Definition:
    name: str
    team: str
    country: str = ""
    region: str = ""
    category: str = ""
    group: str = ""
    field: str = ""
    answer: str = ""

    @classmethod
    def from_revision(cls, revision):
        values = {}
        for item in revision.conditions["all"]:
            key = item["field"]
            if key.startswith("answer."):
                values.update(field=key, answer=item["value"])
            else:
                values[key] = item["value"]
        return cls(name=revision.name, team=str(revision.team_id), **values)

    @property
    def key(self):
        return self.country, self.region, self.category, self.group, self.field, self.answer

    @property
    def order(self):
        # Equal specificity is stable by original publication, even after an edit.
        return (
            0 if self.country else 1 if self.region else 2,
            0 if self.category else 1 if self.group else 2,
            0 if self.field else 1,
        )

    def configuration(self, choices):
        if not all(isinstance(s, str) for s in (*self.key, self.team)):
            raise ValidationError("Choose values from the available lists.")
        if self.country and self.region:
            raise ValidationError("Choose either a country or a region.")
        if self.category and self.group:
            raise ValidationError("Choose either a category or a group.")
        if self.team not in choices.teams:
            raise ValidationError({"team": "Choose an active team."})
        tests = [
            {"field": key, "op": "eq", "value": getattr(self, key)}
            for key in ("country", "region", "category", "group")
            if getattr(self, key)
        ]
        _check_answer(choices, self.field, self.answer, self.category, self.group)
        if self.field:
            tests.append({"field": self.field, "op": "eq", "value": self.answer})
        return dict(
            name=services._text(self.name, "name", 120),
            event=Event.CREATED,
            team_id=choices.teams[self.team].pk,
            conditions=validate_conditions({"all": tests}, choices.catalog),
            stop=True,
        )


def _check_answer(choices, field, answer, category, group):
    if not field and not answer:
        return
    if not isinstance(field, str) or field not in choices.answer_categories or not answer:
        raise ValidationError("Choose a form field and one of its answers together.")
    required_category = choices.answer_categories[field]
    if (category and category != required_category) or (
        group and group != choices.parents[required_category]
    ):
        raise ValidationError("Choose a field from a form offered for this category or group.")


def rules():
    return (
        Rule.objects.filter(placement=True)
        .select_related("current__team__laboratory")
        .order_by("retired", "position", "pk")
    )


def _all_active():
    # The exclusive publication lock is also held by the ordinary rule editor.
    return list(rules().filter(retired=False))


def _heads(active, rule, expected_revision):
    if rule is None and expected_revision is None:
        return None
    for head in active:
        if (
            head == rule
            and type(expected_revision) is int
            and head.current.number == expected_revision
        ):
            return head
    raise ValidationError(services.STALE)


def _publish(active, rows, *, actor, reason, replacing=None):
    """Publish exactly one new ordering, without issuing a write per shifted position."""
    existing = [rule for rule in active if rule != replacing]
    order = [(Definition.from_revision(r.current), r, None) for r in existing]
    keys = {definition.key for definition, _, _ in order}
    for definition, config in rows:
        if definition.key in keys:
            raise ValidationError("Another placement rule already tests exactly these values.")
        keys.add(definition.key)
        order.append((definition, replacing, config))
    order.sort(key=lambda item: (item[0].order, item[1].pk if item[1] else float("inf")))
    changed, published = [], []
    for position, (_, rule, config) in enumerate(order, start=1):
        if config is not None:
            if rule is None:
                rule = Rule.objects.create(placement=True, position=position)
            published.append(
                services._publish(
                    rule,
                    config,
                    Operation.CHANGED if replacing else Operation.CREATED,
                    actor,
                    reason,
                    position=position,
                )
            )
        elif rule.position != position:
            rule.position = position
            changed.append(rule)
    Rule.objects.bulk_update(changed, ["position"])
    return published


@transaction.atomic
def save(*, actor, definition, reason, rule=None, expected_revision=None):
    actor, reason = services._editor(actor, reason)
    choices = directory(actor)
    active = _all_active()
    current = _heads(active, rule, expected_revision)
    config = definition.configuration(choices)
    if current and all(getattr(current.current, k) == v for k, v in config.items()):
        raise ValidationError("Change at least one setting before saving.")
    return _publish(active, [(definition, config)], actor=actor, reason=reason, replacing=current)[
        0
    ]


@transaction.atomic
def retire(*, actor, rule, expected_revision, reason):
    actor, reason = services._editor(actor, reason)
    if not locations_enabled():
        raise PermissionDenied
    active = _all_active()
    current = _heads(active, rule, expected_revision)
    if current is None:
        raise ValidationError(services.STALE)
    _publish(active, [], actor=actor, reason=reason, replacing=current)
    return services._publish(
        current, services._copy(current.current), Operation.RETIRED, actor, reason, position=0
    )


@transaction.atomic
def trial(*, actor, category, country="", field="", answer=""):
    choices = directory(actor)
    if not isinstance(category, str) or category not in choices.categories:
        raise ValidationError({"category": "Choose an available category."})
    if not isinstance(country, str):
        raise ValidationError({"country": "Choose a country from the list."})
    _check_answer(choices, field, answer, category, "")
    selected = choices.categories[category]
    data = {
        "category": category,
        "group": choices.parents[category],
        "country": country,
        "region": choices.regions.get(country, ""),
    }
    if field:
        data[field] = [answer] if choices.catalog[field].multiple else answer
    team = choices.teams.get(str(selected.default_team_id))
    if team is None:
        team = next((t for t in choices.teams.values() if t.is_default), None)
    # Include the category's starting priority, as on the ordinary sample page.
    catalog = {**choices.catalog, "priority": Field("Priority", tuple(Priority.choices))}
    data["priority"] = selected.default_priority
    return engine.try_rules(
        actor=actor,
        facts=sample_facts(data, catalog),
        team=team,
        priority=selected.default_priority,
    )


def _warnings(entries, choices):
    """Find fully covered rows without expanding a country × category × answer table.

    Each bit represents a country, plus one bit for a ticket without a recorded
    country. A narrower test on an answer cannot hide the no-form intake path.
    Multiple earlier rules can jointly cover a whole region or category group.
    """
    countries = {code: 1 << index for index, (code, _) in enumerate(COUNTRIES)}
    everywhere = (1 << (len(countries) + 1)) - 1
    regions = defaultdict(int)
    for code, region in choices.regions.items():
        regions[region] |= countries.get(code, 0)
    groups = defaultdict(list)
    for pk, group in choices.parents.items():
        groups[group].append(pk)
    covered, answers = defaultdict(int), defaultdict(int)
    for identity, row, conditions in entries:
        if row.team not in choices.teams:
            yield identity, "Inactive team. This rule will be skipped."
            continue
        try:
            validate_conditions(conditions, choices.catalog)
            _check_answer(choices, row.field, row.answer, row.category, row.group)
        except ValidationError:
            yield identity, "Unreachable. A condition is unavailable or has changed."
            continue
        places = (
            countries[row.country]
            if row.country
            else regions[row.region]
            if row.region
            else everywhere
        )
        if row.field:
            categories = [choices.answer_categories[row.field]]
        elif row.category:
            categories = [row.category]
        elif row.group:
            categories = groups[row.group]
        else:
            categories = choices.parents
        if not places or not categories:
            yield identity, "Unreachable. No active ticket matches these selections."
            continue
        possible = False
        for category in categories:
            prior = covered[category]
            if row.field:
                key = (category, row.field, row.answer)
                prior |= answers[key]
                answers[key] |= places
            else:
                covered[category] |= places
            if places & ~prior:
                possible = True
        if not possible:
            yield identity, "Unreachable. Earlier rules cover every matching ticket."


def warnings(rules, directory):
    """Return explanations by id, for active placement rules in evaluation order."""
    return dict(
        _warnings(
            (
                (r.pk, Definition.from_revision(r.current), r.current.conditions)
                for r in rules
                if not r.retired
            ),
            directory,
        )
    )
