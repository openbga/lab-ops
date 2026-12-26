"""Render a bounded set of ordinary form fields. Changes to the rows redisplay the form
without a save, with the same behavior in the shared dialog and on a plain HTML page.
"""

import json
import re
from dataclasses import dataclass

from django import forms
from django.core.exceptions import BadRequest, ValidationError
from django.utils.translation import gettext_lazy as _

from .conditions import MAX_TESTS, MAX_VALUES, OPERATOR_LABELS, validate_conditions
from .pickers import value_codes, value_field

MODES = [("all", _("All must match")), ("any", _("Any can match"))]
REVIEW_PREFIX = "review:"


@dataclass
class Group:
    mode: str
    tests: list

    @classmethod
    def from_rule(cls, conditions):
        mode, items = next(iter(conditions.items()))
        root = cls(mode, [item for item in items if "field" in item])
        nested = [cls(*next(iter(item.items()))) for item in items if "field" not in item]
        return [root, *nested]


def compact_values(post, name, key):
    """Decode one list without accepting a second source for the same choices."""
    if name in post or len(post.getlist(key)) != 1:
        raise BadRequest("Ambiguous condition values.")
    try:
        values = json.loads(post[key])
        if not isinstance(values, list) or not values:
            raise ValueError
        for value in values:
            if not isinstance(value, str) or "\x00" in value:
                raise ValueError
            # JSON can escape a lone surrogate that a form error cannot display.
            value.encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise BadRequest("Invalid condition values.") from exc
    return values


def condition_post(post):
    """Normalize compact and repeated choices before refreshing or binding a condition."""
    lists = [
        key
        for key, values in post.lists()
        if (key.endswith("_values") or len(values) > 1)
        and re.fullmatch(r"t[0-9]{1,2}_[0-9]{1,2}_values?", key)
    ]
    if not lists:
        return post
    if len(lists) > MAX_TESTS:
        raise BadRequest("Invalid number of conditions.")
    data = post.copy()
    for key in lists:
        prefix, _, suffix = key.rpartition("_")
        name = f"{prefix}_value"
        if suffix == "values":
            values = compact_values(post, name, key)
            if len(values) > MAX_VALUES:
                raise BadRequest("Invalid condition values.")
            data.setlist(name, values)
        # A comparison change submits the old multi-select. A single-value
        # widget would silently choose its last item, even on a direct save.
        if post.get(f"{prefix}_op") != "in" and len(data.getlist(name)) > 1:
            data.pop(name)
    return data


def _posted_groups(data):
    # A count for the root, then each subgroup. Bound these before building any widgets.
    counts = data.get("counts", "").split(",")
    if (
        len(counts) > MAX_TESTS + 1
        or any(not s.isascii() or not s.isdecimal() or len(s) > 2 for s in counts)
        or sum(map(int, counts)) > MAX_TESTS
    ):
        raise BadRequest("Invalid number of conditions.")
    groups = []
    for group, count in enumerate(counts):
        tests = []
        for index in range(int(count)):
            prefix = f"t{group}_{index}_"
            key = data.get(prefix + "field", "")
            op = data.get(prefix + "op", "eq")
            value = (data.getlist if op == "in" else data.get)(prefix + "value")
            test = {"field": key, "op": op, "value": value}
            previous = data.get(prefix + "previous", "")
            if previous.removeprefix(REVIEW_PREFIX) != key:
                # A previous answer or organization ID must never become the comparison
                # value of the new field, even if it too has an option with this ID.
                test.update(op="eq", value="")
            else:
                if kind := data.get(prefix + "kind"):
                    test["kind"] = kind
                if previous.startswith(REVIEW_PREFIX):
                    test["review"] = data.get(prefix + "confirm")
            tests.append(test)
        groups.append(Group(data.get(f"group{group}", "all"), tests))
    return groups


def _update(groups, action):
    can_add = sum(len(g.tests) for g in groups) < MAX_TESTS
    for g, group in enumerate(groups):
        if action == f"add-{g}" and can_add:
            group.tests.append({})
            return f"t{g}_{len(group.tests) - 1}_field"
        if g and action == f"remove-group-{g}":
            groups.pop(g)
            return "group0"
        for index, test in enumerate(group.tests):
            prefix = f"t{g}_{index}_"
            if action == f"remove-{g}-{index}":
                group.tests.pop(index)
                return f"group{g}"
            if action in (prefix + "field", prefix + "op"):
                if action.endswith("field") and test["field"]:
                    return prefix + "op"
                if test["op"] != "empty":
                    return prefix + "value"
                return prefix + "op"
    if action == "add-group" and can_add and len(groups) <= MAX_TESTS:
        groups.append(Group("any", [{}]))
        return f"group{len(groups) - 1}"
    return "event"


def ticket_field_choices(catalog):
    """Group only fields offered for this event and reader."""
    ticket, directory, answers, approval, before, after = [], [], [], [], [], []
    for key, field in catalog.items():
        if key.startswith("from."):
            group = before
        elif key.startswith("to."):
            group = after
        elif key.startswith("answer."):
            group = answers
        elif key.startswith("approval_"):
            group = approval
        elif key.startswith(("client", "site")):
            group = directory
        else:
            group = ticket
        group.append((key, field.label))
    groups = [
        (_("Approval decision"), approval),
        (_("Ticket"), ticket),
        (_("Organization and site"), directory),
        (_("Form answers"), answers),
        (_("Changed from"), before),
        (_("Changed to"), after),
    ]
    return [(label, options) for label, options in groups if options]


def _review_choices(form, row, prefix, test, field):
    # A multi-select only posts the options it can still show. Carry the need
    # for confirmation with the row across comparison changes and renumbering.
    missing = test["op"] == "in" and any(
        value and not field.has_choice(value) for value in test["value"]
    )
    if not missing and "review" not in test:
        return
    if missing and form.is_bound:
        # The value field rejects a newly stale submission. Draw the next
        # confirmation unchecked, even if an earlier loss was accepted.
        form = forms.Form()
        form.fields[prefix + "previous"] = forms.CharField(widget=forms.HiddenInput)
        row["previous"] = form[prefix + "previous"]
    # Reuse the previous field so each checkbox replaces a missing choice
    # without adding to the original POST length on a page without scripts.
    row["previous"].field.initial = REVIEW_PREFIX + test["field"]
    form.fields[prefix + "confirm"] = forms.BooleanField(
        label=_("Remove unavailable choices"), initial=False if missing else test["review"]
    )
    row["confirm"] = form[prefix + "confirm"]


def attach_conditions(form, request, catalog, conditions, action, *, choices=None, post=None):
    """Add fields to the parent form, grouped for its template and validation."""
    groups = (
        _posted_groups(request.POST if post is None else post)
        if request.method == "POST"
        else Group.from_rule(conditions)
    )
    form.focus = _update(groups, action) if action else ""
    form.can_add = sum(len(g.tests) for g in groups) < MAX_TESTS
    form.can_group = form.can_add and len(groups) <= MAX_TESTS
    form.initial["counts"] = ",".join(str(len(g.tests)) for g in groups)
    if choices is None:
        choices = [(key, item.label) for key, item in catalog.items()]
    choices = [("", "Choose a field…"), *choices]
    form.groups = []
    for g, group in enumerate(groups):
        name = f"group{g}"
        form.fields[name] = forms.ChoiceField(
            label="Match within group" if g else "Match conditions and groups",
            choices=MODES,
            initial=group.mode,
        )
        rows = []
        for index, test in enumerate(group.tests):
            prefix = f"t{g}_{index}_"
            key = test.get("field", "")
            field = catalog.get(key)
            if field is None or test.get("kind", field.kind) != field.kind:
                # Do not put a protected, removed or retyped answer back into the form.
                field = None
            form.fields[prefix + "field"] = forms.ChoiceField(
                label="Field",
                choices=choices,
                initial=key if field else "",
                widget=forms.Select(attrs={"data-rule-refresh": ""}),
            )
            row = {"field": form[prefix + "field"], "unavailable": bool(key and not field)}
            if field:
                form.fields[prefix + "previous"] = forms.CharField(
                    initial=key, widget=forms.HiddenInput
                )
                if "answer." in key:
                    form.fields[prefix + "kind"] = forms.CharField(
                        initial=field.kind, widget=forms.HiddenInput
                    )
                    row["kind"] = form[prefix + "kind"]
                op = test.get("op", "eq")
                labels = OPERATOR_LABELS
                if field.multiple:
                    labels = {**labels, "eq": "includes", "in": "includes any of"}
                form.fields[prefix + "op"] = forms.ChoiceField(
                    label="Comparison",
                    choices=[(code, labels[code]) for code in field.operators],
                    initial=op,
                    widget=forms.Select(attrs={"data-rule-refresh": ""}),
                )
                row.update(op=form[prefix + "op"], previous=form[prefix + "previous"])
                if op != "empty":
                    picker = value_field(
                        request, key, field, label="Value", multiple=op == "in", required=True
                    )
                    picker.initial = test.get("value")
                    form.fields[prefix + "value"] = picker
                    row["value"] = form[prefix + "value"]
                _review_choices(form, row, prefix, test, field)
            rows.append(row)
        form.groups.append((form[name], rows))


def read_conditions(form, catalog):
    data = form.cleaned_data
    groups = []
    for mode, rows in form.groups:
        items = []
        for row in rows:
            key = data[row["field"].name]
            if not row.get("op") or key != data[row["previous"].name].removeprefix(REVIEW_PREFIX):
                raise ValidationError("Refresh choices and check the condition again.")
            test = {
                "field": key,
                "op": data[row["op"].name],
                "value": value_codes(data[row["value"].name]) if "value" in row else "",
            }
            if "kind" in row:
                test["kind"] = data[row["kind"].name]
            items.append(test)
        groups.append({data[mode.name]: items})
    root, *nested = groups
    next(iter(root.values())).extend(nested)
    return validate_conditions(root, catalog)
