"""The ticket facts a rule can read. Load choices once per editor, import or preview.

Rules store identifiers and codes. Labels can change without changing a rule's meaning.
Only authorized setup callers need this directory. Running a rule needs no directory.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import cached_property

from django.core.exceptions import ValidationError

from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client, ClientSite, OrganizationType
from core.vocabulary import US_STATES
from desk.models import Channel, Status
from jobs.actor import system_account_ids
from request_forms.kinds import YES_NO
from request_forms.models import (
    CHOICE_KINDS,
    CatalogItem,
    FieldKind,
    RequestTemplate,
    TemplateField,
)
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team

ANSWER_KINDS = CHOICE_KINDS | {
    FieldKind.NUMBER,
    FieldKind.YES_NO,
    FieldKind.CONFIRMATION,
    FieldKind.ITEMS,
}
MULTIPLE = frozenset({FieldKind.MULTIPLE_CHOICE, FieldKind.ITEMS})
CHANGE_FIELDS = frozenset({"team", "assignee", "status", "category", "group", "priority"})
# Whole-number answers can have 14 digits, fractional answers up to 4 decimal places.
NUMBER = re.compile(r"-?(?:[0-9]{1,14}(?:\.[0-9]{1,4})?|\.[0-9]{1,4})")


def number(raw):
    if not isinstance(raw, str) or not NUMBER.fullmatch(raw):
        raise ValidationError("Enter a number with up to 14 whole digits and 4 decimal places.")
    return Decimal(raw)


@dataclass(frozen=True)
class Field:
    label: str
    choices: tuple[tuple[str, str], ...] = ()
    kind: str = FieldKind.CHOICE
    change: bool = False

    @cached_property
    def _labels(self):
        # A file import may check the same column thousands of times.
        return dict(self.choices)

    @property
    def multiple(self):
        return self.kind in MULTIPLE

    @property
    def operators(self):
        if self.kind == FieldKind.NUMBER:
            ops = ("eq", "gt", "gte", "lt", "lte")
        elif self.kind in CHOICE_KINDS or self.kind == FieldKind.ITEMS:
            ops = ("eq", "in")
        else:
            ops = ("eq",)
        return (*ops, "empty") if self.change else ops

    def parse(self, raw):
        """Check one condition operand, table cell or sample value. Never echo bad input."""
        if self.kind == FieldKind.NUMBER:
            return number(raw)
        if not isinstance(raw, str) or raw not in self._labels:
            raise ValidationError(f"Choose an available value for {self.label}.")
        if self.kind in (FieldKind.YES_NO, FieldKind.CONFIRMATION):
            return raw == "yes"
        return raw

    def display(self, raw):
        if self.kind == FieldKind.NUMBER:
            return format(self.parse(raw), "f")
        return self._labels.get(raw, "Unavailable value")


def _choices(rows):
    return tuple((str(pk), name) for pk, name in rows)


def _answers():
    fields = list(
        TemplateField.objects.filter(
            is_active=True,
            template__is_active=True,
            holds_patient_information=False,
            kind__in=ANSWER_KINDS,
        )
        .order_by("template__name", "position", "pk")
        .values_list("pk", "template__name", "label", "kind", "choices", "catalog_id")
    )
    catalog_ids = {row[-1] for row in fields if row[-1] is not None}
    items = defaultdict(list)
    for item in CatalogItem.objects.filter(
        catalog_id__in=catalog_ids, is_active=True, catalog__is_active=True
    ).only("pk", "name", "catalog_id", "code"):
        items[item.catalog_id].append((str(item.pk), str(item)))
    for pk, form, label, kind, options, catalog_id in fields:
        if kind in CHOICE_KINDS:
            choices = tuple((value, value) for value in options)
        elif kind == FieldKind.ITEMS:
            choices = tuple(items[catalog_id])
        elif kind == FieldKind.YES_NO:
            choices = YES_NO
        elif kind == FieldKind.CONFIRMATION:
            choices = (("yes", "Confirmed"),)
        else:
            choices = ()
        yield f"answer.{pk}", Field(f"{form} · {label}", choices, kind)


def _change_fields(catalog):
    staff = (
        User.objects.filter(
            is_active=True,
            client_id__isnull=True,
            groups__name__in=ROLES,
            team_memberships__team__is_active=True,
        )
        .exclude(pk__in=system_account_ids())
        .order_by("username")
        .distinct()
        .values_list("pk", "username")
    )
    teams = Team.objects.filter(is_active=True).values_list("pk", "name")
    catalog.update(
        team=Field("Team", _choices(teams)),
        assignee=Field("Assignee", _choices(staff)),
        status=Field("Status", tuple(Status.choices)),
    )
    for name, field in list(catalog.items()):
        if name in CHANGE_FIELDS or name.startswith("answer."):
            for direction in ("from", "to"):
                catalog[f"{direction}.{name}"] = replace(
                    field, label=f"{field.label} changed {direction}", change=True
                )


def load_catalog(*, changes=False):
    """Choices shared by conditions, samples and decision tables. No queries per rule."""
    groups, categories = [], []
    for pk, name, parent_id, parent_name, active in RequestCategory.objects.filter(
        is_active=True
    ).values_list("pk", "name", "parent_id", "parent__name", "parent__is_active"):
        if parent_id is None:
            groups.append((str(pk), name))
        elif active:
            categories.append((str(pk), f"{parent_name} · {name}"))
    clients = _choices(Client.objects.filter(is_active=True).values_list("pk", "name"))
    sites = tuple(
        (str(pk), f"{organization} · {name}")
        for pk, organization, name in ClientSite.objects.filter(
            is_active=True, client__is_active=True
        ).values_list("pk", "client__name", "name")
    )
    forms = RequestTemplate.objects.filter(is_active=True).values_list("pk", "name")
    catalog = {
        "category": Field("Category", tuple(categories)),
        "group": Field("Category group", tuple(groups)),
        "channel": Field("Channel", tuple(Channel.choices)),
        "priority": Field("Priority", tuple(Priority.choices)),
        "client": Field("Organization", clients),
        "client_type": Field("Organization type", tuple(OrganizationType.choices)),
        "client_parent": Field("Parent organization", clients),
        "client_state": Field("Organization state", US_STATES),
        "site": Field("Site", sites),
        "site_kind": Field("Site kind", tuple(ClientSite.Kind.choices)),
        "site_state": Field("Site state", US_STATES),
        "form": Field("Ticket form", _choices(forms)),
    }
    catalog.update(_answers())
    if changes:
        _change_fields(catalog)
    return catalog
