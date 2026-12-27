"""Form-local controls for the shared ticket condition editor and trial."""

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.forms.models import model_to_dict
from django.shortcuts import get_object_or_404
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from core.forms import REASON_HELP
from core.ids import whole_number
from core.lookups import Lookup, register, staff_label
from decision_tables.approvers import available_tables, eligible_teams, eligible_users
from locations.models import region_for_country
from request_forms.models import RequestTemplate
from request_forms.services import STALE, require_setup
from routing.condition_sample import check_sample_lists, sample_field
from routing.conditions import test_fields
from routing.editor import attach_conditions, compact_values, condition_post, read_conditions
from routing.facts import sample_facts
from routing.forms import RecipientSelect, _redisplay
from routing.pickers import value_codes
from service_levels.models import BusinessCalendar

from .eligibility import amount_fields
from .setup import EVERY_TICKET, MAX_HOURS, MAX_STEPS, catalog_for

BASIC_LIMIT = 3


def _staff(request):
    require_setup(request.user)
    template = get_object_or_404(
        RequestTemplate.objects.select_related("category"),
        pk=whole_number(request.GET.get("template")),
    )
    return eligible_users(template)


register(
    Lookup(
        "approval-staff",
        _staff,
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


class StaffPicker(RecipientSelect):
    unavailable_label = _("Unavailable approvers")

    def value_from_datadict(self, data, files, name):
        values = super().value_from_datadict(data, files, name)
        if not any(value.startswith("[") for value in values):
            return values
        values = compact_values(data, name=None, key=name)
        limit = settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
        if limit is None or len(values) <= limit:
            return values

        # Bound the database lookup by the eligible directory for lists too large
        # for an ordinary POST. Keep a missing selection visible and invalid.
        selected = set(values)
        eligible = self.choices.queryset.values_list("pk", flat=True)
        choices = [str(pk) for pk in eligible if str(pk) in selected]
        if len(choices) < len(selected):
            choices.append("unavailable")
        return choices

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?template={self.template_id}"
        return attrs


class StepSelect(forms.Select):
    """Keep an unavailable choice selected until the editor replaces or clears it."""

    def __init__(self, unavailable_label):
        super().__init__()
        self.unavailable_label = unavailable_label

    def optgroups(self, name, value, attrs=None):
        groups = super().optgroups(name, value, attrs)
        if any(value) and not any(opt["selected"] for _, opts, _ in groups for opt in opts):
            option = self.create_option(
                name, "unavailable", self.unavailable_label, True, len(groups)
            )
            groups.append((None, [option], len(groups)))
        return groups


def _hours(label, help_text):
    return forms.IntegerField(
        label=label,
        min_value=1,
        max_value=MAX_HOURS,
        required=False,
        help_text=help_text,
        widget=forms.NumberInput(attrs={"unit": "hours"}),
    )


def _basic(key):
    return key == "priority" or key.startswith("answer.")


def _is_basic(conditions):
    tests = conditions.get("all")
    return (
        tests is not None
        and len(tests) <= BASIC_LIMIT
        and all(_basic(test.get("field", "")) for test in tests)
    )


class StepForm(forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    name = forms.CharField(
        max_length=120, help_text="The client sees this name if you select Client organization."
    )
    key = forms.SlugField(
        required=False,
        max_length=60,
        help_text="A permanent code for ticket rules. Leave blank to use the name.",
    )
    position = forms.TypedChoiceField(coerce=int, help_text="Other active steps move to make room.")
    instructions = forms.CharField(
        label="What to check",
        help_text="The client sees these instructions if you select Client organization.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    client_approval = forms.BooleanField(
        label="Client organization",
        required=False,
        help_text="Ask a portal approver from the ticket’s organization. "
        "Leave named staff, team and approval table blank.",
    )
    require_signature = forms.BooleanField(
        label="Require signature",
        required=False,
        help_text="Staff must sign their decision.",
    )
    people = forms.ModelMultipleChoiceField(
        label="Named staff",
        queryset=None,
        widget=StaffPicker("approval-staff"),
        required=False,
        error_messages={
            "invalid_choice": _("Remove unavailable approvers before saving."),
            "invalid_pk_value": _("Remove unavailable approvers before saving."),
        },
    )
    team = forms.ModelChoiceField(
        queryset=None,
        empty_label="No team",
        widget=StepSelect(_("Unavailable team")),
        required=False,
        error_messages={"invalid_choice": _("Choose another team or clear this selection.")},
    )
    table = forms.ModelChoiceField(
        label="Approval table",
        queryset=None,
        empty_label="No lookup",
        required=False,
        help_text="To use the matching row’s approvers, leave named staff and team blank. "
        "A ticket with no matching row skips this step.",
    )
    amount_field = forms.ModelChoiceField(
        queryset=None,
        empty_label=_("No amount"),
        widget=StepSelect(_("Unavailable amount field")),
        required=False,
        error_messages={
            "invalid_choice": _("Choose another field or select No amount and clear the margin.")
        },
        help_text="For client approval, choose a visible number field that holds the amount.",
    )
    margin = forms.DecimalField(
        required=False,
        max_digits=14,
        decimal_places=4,
        min_value=0,
        help_text="Ask again if a correction takes the amount above the last approved value "
        "plus this margin. Use the same units. Zero asks again on any increase.",
    )
    advanced = forms.BooleanField(required=False, widget=forms.HiddenInput)
    counts = forms.CharField(widget=forms.HiddenInput)
    target_hours = _hours("Decision target", "Count from when someone asks for this decision.")
    calendar = forms.ModelChoiceField(
        label="Business calendar",
        queryset=BusinessCalendar.objects.filter(is_active=True),
        empty_label=_("Around the clock"),
        widget=StepSelect(_("Unavailable calendar")),
        required=False,
        error_messages={
            "invalid_choice": _("Choose an active calendar or select Around the clock.")
        },
    )
    reminder_hours = _hours("Remind every", "Count elapsed hours, including closed hours.")
    active = forms.BooleanField(
        required=False, help_text="Clear to leave this step off future tickets."
    )
    reason = forms.CharField(
        label="Reason for change",
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, request, template, step):
        post = condition_post(request.POST) if request.method == "POST" else None
        action = request.POST.get("adjust")
        count = template.approval_steps.filter(active=True).exclude(pk=step and step.pk).count()
        last = min(count + 1, MAX_STEPS)
        conditions = (step and step.conditions) or EVERY_TICKET
        initial = model_to_dict(step) if step else {"position": last}
        # These controls submit a blank when cleared. Bind omitted values normally
        # so saved choices still go through the current eligibility checks.
        if post is not None and step:
            post = post.copy()
            for name in (
                "team",
                "table",
                "amount_field",
                "margin",
                "target_hours",
                "calendar",
                "reminder_hours",
            ):
                if initial[name] is not None:
                    post.setdefault(name, str(initial[name]))
        initial.update(expected_revision=template.revision, advanced=not _is_basic(conditions))
        super().__init__(None if action else post, initial=initial)
        self.step = step
        self.privacy = template.category.preset == "privacy"
        self.fields["position"].choices = [(i, i) for i in range(1, last + 1)]
        self.fields["people"].widget.template_id = template.pk
        self.fields["people"].queryset = eligible_users(template)
        self.fields["people"].label_from_instance = staff_label
        self.fields["team"].queryset = eligible_teams(template)
        self.fields["table"].queryset = available_tables(request.user, template)
        if self.privacy:
            for name in ("client_approval", "amount_field", "margin"):
                self.fields.pop(name)
            self.fields["name"].help_text = ""
            self.fields["instructions"].help_text = ""
        else:
            self.fields["amount_field"].queryset = amount_fields(template.pk)
        if step:
            self.fields.pop("key")
            if not step.active:
                initial["position"] = last
        else:
            self.fields.pop("active")
            self.fields.pop("reason")
        if action:
            _redisplay(self, post)
        self.catalog = catalog_for(request.user, template)
        if action == "advanced":
            self.initial["advanced"] = True
        self.basic = not self.fields["advanced"].to_python(self["advanced"].value())
        if self.basic:
            self.catalog = {key: field for key, field in self.catalog.items() if _basic(key)}
        attach_conditions(self, request, self.catalog, conditions, action, post=post)
        if self.basic:
            self.can_add = len(self.groups[0][1]) < BASIC_LIMIT
            self.can_group = False
            self.fields["group0"].widget = forms.HiddenInput()
            if self.focus == "group0":
                self.focus = "name"
        elif action == "advanced":
            self.focus = "group0"

    def clean_key(self):
        key = self.cleaned_data["key"] or slugify(self.cleaned_data.get("name", ""))[:60]
        if not key:
            raise ValidationError("Give a key or a name it can be made from.")
        return key

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        self.conditions = read_conditions(self, self.catalog)
        if self.basic and not _is_basic(self.conditions):
            raise ValidationError(
                "Use up to three conditions and match all, or use rule conditions."
            )
        return data

    def arguments(self):
        return {
            "conditions": self.conditions,
            **{
                name: self.cleaned_data[name]
                for name in self.base_fields
                if name in self.cleaned_data and name not in ("counts", "advanced")
            },
        }


class TrialForm(forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)

    def __init__(self, request, template, plan):
        super().__init__(
            request.POST if request.method == "POST" else None,
            initial={"expected_revision": template.revision},
        )
        self.template = template
        self.has_client_approval = any(item["step"].client_approval for item in plan["rows"])
        needed = {"priority"}
        for item in plan["rows"]:
            step = item["step"]
            if item["dormant"]:
                continue
            needed.update(test_fields(step.conditions or EVERY_TICKET))
            if step.table_id:
                needed.update(step.table.current_version.columns)
        if "region" in needed:
            needed.add("country")
        self.catalog = {key: field for key, field in plan["catalog"].items() if key in needed}
        # These three facts are fixed by the form and cannot be spoofed by a sample.
        self.constants = {
            "category": str(template.category_id),
            "group": str(template.category.parent_id),
            "form": str(template.pk),
        }
        for key, field in self.catalog.items():
            if key not in self.constants:
                self.fields[key] = sample_field(request, key, field)
        if "priority" in self.fields:
            self.fields["priority"].initial = template.category.default_priority
        if "region" in self.fields:
            self.fields["region"].help_text = "Leave blank to use the country’s current region."

    def clean(self):
        data = super().clean()
        check_sample_lists(self, self.catalog)
        if self.errors:
            return data
        if data["expected_revision"] != self.template.revision:
            raise ValidationError(STALE)
        values = {k: value_codes(v) for k, v in data.items() if k in self.catalog}
        values.update({key: value for key, value in self.constants.items() if key in self.catalog})
        if values.get("country") and not values.get("region"):
            if region := region_for_country(values["country"]):
                values["region"] = str(region.pk)
        self.facts = sample_facts(values, self.catalog)
        return data
