"""Forms of the trend pages. They collect and shape input; every rule on a change (who may make it,
the limits, the rule's and the trend's state) is checked again in nonconformance.trends, whose
refusals the views show on these forms."""

import re
from collections import Counter
from functools import cache

from django import forms
from django.utils import timezone

from core.forms import SearchFilter, StaffChoiceField, StyledForm

from . import trends
from .capa_forms import NUMBER_ATTRS, PROBLEM_HELP
from .forms import RevisionForm, _text
from .models import (
    NC_GROUPINGS,
    PERIOD_LIMITS,
    THRESHOLD_LIMITS,
    TICKET_GROUPINGS,
    Source,
    TicketKind,
    TrendDecision,
    TrendGrouping,
    TrendRule,
)

SHOW_WAITING, SHOW_DECIDED, SHOW_ALL = "", "decided", "any"
ANY_RULE = "Any rule"

NAME_HELP = "What the rule watches for, in your laboratory's words. For example: Labelling errors."
PERIOD_HELP = (
    f"Counted over this many days, today included ({PERIOD_LIMITS[0]} to {PERIOD_LIMITS[1]})."
)
THRESHOLD_HELP = (
    "A trend is reached when this many records or more, not counted by this rule before, "
    f"fall in one group within the period ({THRESHOLD_LIMITS[0]} to {THRESHOLD_LIMITS[1]})."
)


class TrendFilter(SearchFilter):
    show = forms.ChoiceField(
        required=False,
        label="Show",
        choices=[
            (SHOW_WAITING, "Waiting for a decision"),
            (SHOW_DECIDED, "Decided"),
            (SHOW_ALL, "All"),
        ],
    )
    decision = forms.ChoiceField(
        required=False,
        choices=[
            ("", "Any decision"),
            *((v, label) for v, label in TrendDecision.choices if v != TrendDecision.WITHDRAWN),
        ],
    )
    rule = forms.ChoiceField(required=False, label="Rule")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Every rule, retired ones included (the list's view already checked the reader may read
        # trends and rules).
        @cache
        def choices():
            return [("", ANY_RULE), *rule_choices()]

        self.fields["rule"].choices = choices


# What a browser collapses in an option's text: ASCII whitespace only (the HTML standard's), not a
# no-break or an em space.
HTML_SPACES = re.compile(r"[ \t\n\f\r]+")


def shown(text):
    """`text` as a browser shows it in a list's option: each run of ASCII whitespace as one space,
    none at either end."""
    return HTML_SPACES.sub(" ", text).strip(" ")


def rule_choices(taken=(ANY_RULE,)):
    """(id, label) of every rule: a rule in use by its name, a retired one with the days it was
    written and retired, so a name used again after a rule was retired reads differently. A label
    that would read like another choice, `taken` ones included, is numbered, in the order the rules
    were written, until every choice reads differently."""
    zone = timezone.get_default_timezone()
    rows = list(TrendRule.objects.order_by("pk"))
    bases = {}
    for rule in rows:
        label = shown(rule.name)
        if rule.retired_at is not None:
            written = timezone.localdate(rule.created_at, zone)
            retired = timezone.localdate(rule.retired_at, zone)
            label = f"{label} (written {written:%Y-%m-%d}, retired {retired:%Y-%m-%d})"
        bases[rule.pk] = label
    repeated = Counter(bases.values())
    used = set(taken)
    labels = {}
    for rule in rows:  # oldest first, so the numbers follow the order the rules were written
        base = bases[rule.pk]
        label, number = base, 0
        if repeated[base] > 1 or base in used:
            number = 1
            label = f"{base} ({number})"
        while label in used:
            number += 1
            label = f"{base} ({number})"
        used.add(label)
        labels[rule.pk] = label
    in_use = sorted((rule for rule in rows if rule.retired_at is None), key=lambda r: r.name)
    retired = sorted((rule for rule in rows if rule.retired_at), key=lambda r: (r.retired_at, r.pk))
    return [(str(rule.pk), labels[rule.pk]) for rule in [*in_use, *retired]]


def _period():
    return forms.IntegerField(
        label="Period in days",
        min_value=PERIOD_LIMITS[0],
        max_value=PERIOD_LIMITS[1],
        help_text=PERIOD_HELP,
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )


def _threshold():
    return forms.IntegerField(
        label="Threshold",
        min_value=THRESHOLD_LIMITS[0],
        max_value=THRESHOLD_LIMITS[1],
        help_text=THRESHOLD_HELP,
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )


class TrendRuleForm(StyledForm, forms.Form):
    """A new trend rule. What it counts is fixed once it is written."""

    name = forms.CharField(max_length=120, help_text=NAME_HELP)
    sources = forms.MultipleChoiceField(
        required=False,
        label="Sources counted",
        choices=Source.choices,
        widget=forms.CheckboxSelectMultiple,
        help_text="Leave every box empty to count nonconformances from every source. Fixed once "
        "the rule is saved.",
    )
    grouping = forms.ChoiceField(
        label="Grouping",
        choices=[(key, TrendGrouping(key).label) for key in NC_GROUPINGS],
        widget=forms.RadioSelect,
        help_text="By area counts each area on its own and leaves out records with no area. "
        "Fixed once the rule is saved.",
    )
    period_days = _period()
    threshold = _threshold()


class TicketRuleForm(StyledForm, forms.Form):
    name = forms.CharField(max_length=120, help_text="For example, Repeat pickup requests.")
    ticket_kind = forms.ChoiceField(
        label="Count",
        choices=TicketKind.choices,
        widget=forms.RadioSelect,
        help_text="Count every ticket or only those marked as complaints.",
    )
    categories = forms.TypedMultipleChoiceField(
        coerce=int,
        label="Categories",
        help_text="Choose one or more. Restricted tickets never count, even for supervisors.",
    )
    grouping = forms.ChoiceField(
        label="Grouping",
        choices=[(key, key.label) for key in TICKET_GROUPINGS],
        widget=forms.RadioSelect,
        help_text=(
            "Grouping by client organization combines categories and skips tickets "
            "without an organization."
        ),
    )
    period_days = _period()
    threshold = _threshold()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        categories = [(c.pk, trends.category_label(c)) for c in trends.ticket_categories()]
        self.fields["categories"].choices = categories
        if not categories:
            message = "No active, unrestricted categories. Ask an administrator to set one up."
            self.fields["categories"].help_text = message


class TrendRuleChangeForm(RevisionForm):
    """A rule's name, period and threshold, with the reason for the change."""

    name = forms.CharField(max_length=120, help_text=NAME_HELP)
    period_days = _period()
    threshold = _threshold()
    reason = _text(
        "Reason",
        rows=2,
        max_length=2000,
        help_text="Why the rule changes. Kept with the change in the change history, which "
        "reviewers read in Audit review.",
    )


class RetireRuleForm(RevisionForm):
    reason = _text(
        "Reason",
        rows=2,
        max_length=2000,
        help_text="Why the rule is no longer needed. It counts no more; the trends it reached "
        "stay.",
    )


class DecisionRevisionForm(RevisionForm):
    reading = forms.CharField(required=False, widget=forms.HiddenInput)


class OpenCapaForm(DecisionRevisionForm):
    """Start a CAPA for a trend; the revision is the trend's."""

    kept_fetched = ("owner",)

    title = forms.CharField(max_length=160)
    problem = _text("Problem statement", rows=6, help_text=PROBLEM_HELP)
    owner = StaffChoiceField(
        required=False,
        label="Owner",
        empty_label="No owner yet",
        help_text="The person who works the CAPA. Leave it empty to choose later.",
    )


class TrendDecisionForm(DecisionRevisionForm):
    """A trend's decision without a new CAPA: an open CAPA linked by its number, or no CAPA with
    the reason. The revision is the trend's."""

    LINK, NO_CAPA = "link", "no_capa"

    decision = forms.ChoiceField(
        label="Decision",
        choices=[(LINK, "Link an open CAPA"), (NO_CAPA, "No CAPA is needed")],
        widget=forms.RadioSelect,
    )
    number = forms.CharField(
        required=False,
        label="CAPA number",
        max_length=40,
        help_text="For example CAPA-000012. To open a new one, use Start a CAPA instead.",
        widget=forms.TextInput(attrs=NUMBER_ATTRS),
    )
    note = _text(
        "Why no CAPA is needed",
        required=False,
        max_length=2000,
        help_text="Required when no CAPA is needed. For example: the records share an area but "
        "not a cause, and each was corrected.",
    )

    def clean(self):
        data = super().clean()
        decision = data.get("decision")
        if decision == self.NO_CAPA and not (data.get("note") or "").strip():
            self.add_error("note", "Say why no CAPA is needed.")
        if decision == self.LINK and not (data.get("number") or "").strip():
            self.add_error("number", "Enter the CAPA's number.")
        return data
