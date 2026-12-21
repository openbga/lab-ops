"""Try the editor's draft against invented facts without executing any actions."""

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from .conditions import matches
from .editor import Group, attach_conditions, condition_post, read_conditions
from .facts import sample_facts
from .fields import event_catalog
from .models import Event
from .pickers import value_codes, value_field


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
                self.fields[key] = value_field(
                    request, key, field, label=field.label, multiple=field.multiple, required=False
                )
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
        self.catalog = event_catalog(request.user, {self["event"].value()})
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
