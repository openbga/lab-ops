"""Sample inputs for rule trials and read-only checks of the editor's draft."""

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from .conditions import matches
from .editor import Group, attach_conditions, compact_values, condition_post, read_conditions
from .facts import sample_facts
from .fields import event_catalog
from .models import Event
from .pickers import value_codes, value_field
from .trigger_forms import posted_events


class SampleSelectMultiple(forms.SelectMultiple):
    def optgroups(self, name, value, attrs=None):
        groups = super().optgroups(name, value, attrs)
        if value and set(value).difference(code for code, _ in self.choices):
            # A preview rechecks the rendered sample automatically. Keep it
            # invalid without disclosing old labels or IDs. Saved options are
            # trimmed and catalog IDs are numeric, so neither can use this code.
            option = self.create_option(
                name, " unavailable ", _("Remove unavailable choices"), True, len(groups)
            )
            groups.append((None, [option], len(groups)))
        return groups

    def value_from_datadict(self, data, files, name):
        key = f"{name}-values"
        if key not in data:
            return super().value_from_datadict(data, files, name)
        values = compact_values(data, name, key)
        # Samples may include the whole catalog. Keep one unavailable choice so
        # validation still rejects a stale sample, even if the catalog shrank.
        selected = set(values)
        choices = [value for value, _ in self.choices if value in selected]
        unavailable = selected.difference(choices)
        if unavailable:
            choices.append(unavailable.pop())
        return choices


def sample_field(request, key, field):
    """Use the same sample controls for draft rules, published rules and approvals."""
    picker = value_field(
        request, key, field, label=field.label, multiple=field.multiple, required=False
    )
    if field.multiple:
        picker.error_messages["invalid_choice"] = _("Check the sample values.")
        picker.widget = SampleSelectMultiple(attrs={"data-rule-sample": ""}, choices=field.choices)
    return picker


def check_sample_lists(form, keys):
    for key in keys:
        # A field can change type before its first use on a ticket. A scalar
        # widget would read a compact list as blank or keep only the last choice.
        if key not in form.cleaned_data or form.catalog[key].multiple:
            continue
        if f"{key}-values" in form.data or len(form.data.getlist(key)) > 1:
            form.add_error(key, _("Check the sample values."))


class ConditionSample(forms.Form):
    """A separate, optional sample. Its values never participate in publication."""

    def __init__(self, request, groups, catalog, *, check=False):
        super().__init__(request.POST if check else None, prefix="sample")
        keys = set()
        for _mode, rows in groups:
            for row in rows:
                if "op" not in row:
                    continue
                key = row["field"].value()
                if catalog[key].change:
                    # An empty side is meaningful only when a change actually occurred.
                    name = key.split(".", 1)[1]
                    keys.update((f"from.{name}", f"to.{name}"))
                else:
                    keys.add(key)
        for key, field in catalog.items():
            if key in keys:
                self.fields[key] = sample_field(request, key, field)
        if not check and request.method == "POST":
            for name, field in self.fields.items():
                self.initial[name] = field.widget.value_from_datadict(
                    request.POST, {}, self.add_prefix(name)
                )


class ConditionCheckForm(forms.Form):
    """Validate only the conditions, even before a name or action is chosen."""

    event = forms.ChoiceField(choices=Event.choices)

    def __init__(self, request):
        super().__init__(condition_post(request.POST))
        self.catalog = event_catalog(
            request.user, set(posted_events(request.POST)) & set(Event.values)
        )
        attach_conditions(self, request, self.catalog, None, None, post=self.data)
        self.sample = ConditionSample(request, self.groups, self.catalog, check=True)

    def result(self):
        incomplete = {"error": _("Complete the conditions to test them.")}
        if not self.is_valid():
            return incomplete
        try:
            conditions = read_conditions(self, self.catalog)
        except ValidationError:
            return incomplete
        if not self.sample.is_valid():
            return {"error": _("Check the sample values.")}
        try:
            facts = sample_facts(
                {k: value_codes(v) for k, v in self.sample.cleaned_data.items()}, self.catalog
            )
        except ValidationError as exc:
            return {"error": exc.messages[0]}
        return {
            "matched": matches(conditions, facts),
            "tests": [
                matches({"all": [test]}, facts)
                for group in Group.from_rule(conditions)
                for test in group.tests
            ],
        }
