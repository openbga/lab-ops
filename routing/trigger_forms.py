"""Bounded event rows for the rule editor. The first keeps the original form names."""

from copy import deepcopy

from django import forms
from django.core.exceptions import BadRequest, ValidationError
from django.utils.translation import gettext_lazy as _

from .fields import event_catalog
from .models import Event
from .pickers import value_codes, value_field
from .triggers import MAX_TRIGGERS, trigger_fields, trigger_rows, validate_triggers

TIMER_FIELDS = {
    Event.TARGET: ("target",),
    Event.ELAPSED: ("state", "minutes", "business"),
}


def posted_events(post):
    # Count contiguous event fields rather than adding another management input
    # to large, script-free forms which may already use Django's upload limit.
    keys = {key for key in post if key.startswith("trigger") and key.endswith("_event")}
    if len(keys) >= MAX_TRIGGERS:
        raise BadRequest("Too many triggers.")
    names = ["event", *(f"trigger{i}_event" for i in range(1, len(keys) + 1))]
    prefixes = {f"trigger{i}" for i in range(len(names))}
    if keys != set(names[1:]) or len(post.getlist("event")) > 1:
        raise BadRequest("Invalid trigger rows.")
    for key, values in post.lists():
        if key.startswith("trigger") and (
            key.partition("_")[0] not in prefixes or len(values) != 1
        ):
            raise BadRequest("Invalid trigger rows.")
    return [post.get(name, "") for name in names]


def _drafts(post, revision):
    if post is None:
        return trigger_rows(revision) if revision else [{"event": Event.CREATED}]
    drafts = []
    for index, event in enumerate(posted_events(post)):
        prefix = f"trigger{index}_"
        timer = {
            key: post.get((prefix if index else "") + key) for key in TIMER_FIELDS.get(event, ())
        }
        row = {"event": event, "timer": timer}
        key = post.get(prefix + "field", "" if prefix + "previous" in post else "any")
        if key != "any":
            condition = {"field": key}
            if key == post.get(prefix + "previous"):
                condition["value"] = post.get(prefix + "value")
                if key.startswith("to.answer."):
                    condition["kind"] = post.get(prefix + "kind")
            row["condition"] = condition
        drafts.append(row)
    return drafts


def _filter(form, request, row, draft, prefix, action):
    choices = trigger_fields(draft["event"], form.catalog)
    condition = draft.get("condition", {})
    key = condition.get("field", "any")
    if (
        key
        and key not in choices
        and action == row["event"].name
        and not (draft["event"] == Event.ANSWER and key.startswith("to.answer."))
    ):
        # Changing the event invalidates its filter. Never transfer the previous
        # selection to an unrelated field with coincidentally equal identifiers.
        key = "any"
    if not choices and key == "any":
        return
    # Priority and status each identify a single field. Offer the new value
    # immediately, including an explicit choice to match every change.
    fixed = draft["event"] in (Event.PRIORITY, Event.STATUS)
    if fixed and key == "any":
        # Older forms and script-free submissions can post just the event.
        # They have not yet been shown the optional value filter.
        if form.is_bound and prefix + "field" not in form.data:
            if prefix + "value" in form.data:
                row["needs_refresh"] = True
            return
        key = next(iter(choices))
        condition = {"value": "any"}
    current = choices.get(key)
    if current and condition.get("kind", current.kind) != current.kind:
        current = None
    name = prefix + "field"
    # A retired or retyped answer must not silently become an unrestricted
    # trigger. Require an explicit choice, even when it was the last field.
    row["unavailable"] = key != "any" and current is None
    options = [(k, form.catalog[k.removeprefix("to.")].label) for k in choices]
    form.fields[name] = forms.ChoiceField(
        label=_("Changed field"),
        choices=[("", _("Choose…")), ("any", _("Any change")), *options],
        initial="" if row["unavailable"] else key,
        required=not form.is_bound or name in form.data,
        widget=forms.Select(attrs={"data-rule-refresh": ""}),
    )
    row["field"] = form[name]
    if current is None:
        return
    if fixed:
        form.fields[name].widget = forms.HiddenInput()
        row["fixed"] = key
    row["change_label"] = current.label
    if form.is_bound and "value" not in condition:
        # A script-free submission can change the field and submit the previous
        # value together. Do not redisplay that value under the new field.
        row["needs_refresh"] = True
        return
    form.fields[prefix + "previous"] = forms.CharField(initial=key, widget=forms.HiddenInput)
    row["previous"] = form[prefix + "previous"]
    if key.startswith("to.answer."):
        form.fields[prefix + "kind"] = forms.CharField(
            initial=current.kind, widget=forms.HiddenInput
        )
        row["kind"] = form[prefix + "kind"]
    picker = value_field(
        request, key, current, label=_("Changes to"), multiple=False, required=True
    )
    if fixed:
        picker.choices = [("any", _("Any change")), *current.choices]
        picker.widget.attrs["data-rule-any"] = "any"
    picker.initial = condition.get("value")
    form.fields[prefix + "value"] = picker
    row["value"] = form[prefix + "value"]


def attach_triggers(form, request, post, revision, action, prototypes):
    drafts = _drafts(post, revision)
    focus = ""
    if action == "add-trigger" and len(drafts) < MAX_TRIGGERS:
        focus = f"trigger{len(drafts)}_event"
        drafts.append({"event": ""})
    elif len(drafts) > 1:
        for index in range(len(drafts)):
            if action == f"remove-trigger-{index}":
                drafts.pop(index)
                index = min(index, len(drafts) - 1)
                focus = f"trigger{index}_event" if index else "event"
                break
    events = {d["event"] for d in drafts if d["event"] in Event.values}
    form.changes = Event.CREATED not in events
    form.has_later_event = bool(events - {Event.CREATED})
    form.catalog = event_catalog(request.user, events)
    form.locations = "country" in form.catalog
    form.can_add_trigger = len(drafts) < MAX_TRIGGERS
    form.trigger_rows = []
    for index, draft in enumerate(drafts):
        prefix = f"trigger{index}_"
        row = {}
        event = draft["event"]
        for key in ("event", *TIMER_FIELDS.get(event, ())):
            name = (prefix if index else "") + key
            field = deepcopy(prototypes[key])
            if key == "event":
                field.initial = event
                if not event:
                    field.choices = [("", _("Choose…")), *Event.choices]
            else:
                field.initial = draft["timer"].get(key)
            form.fields[name] = field
            row[key] = form[name]
        _filter(form, request, row, draft, prefix, action)
        form.trigger_rows.append(row)
        if action == row["event"].name:
            focus = row["event"].name
        elif action == prefix + "field" and "field" in row:
            focus = row.get("value", row["field"]).name
    return focus


def read_triggers(form):
    data = form.cleaned_data
    triggers = []
    for row in form.trigger_rows:
        event = data[row["event"].name]
        trigger = {"event": event}
        if event in TIMER_FIELDS:
            trigger["timer"] = {k: data[row[k].name] for k in TIMER_FIELDS[event]}
        if row.get("needs_refresh"):
            raise ValidationError(_("Refresh choices and check the trigger again."))
        if "value" in row:
            if row.get("fixed") and data[row["value"].name] == "any":
                triggers.append(trigger)
                continue
            key = row.get("fixed") or data[row["field"].name]
            condition = {"field": key, "op": "eq", "value": value_codes(data[row["value"].name])}
            if "kind" in row:
                condition["kind"] = data[row["kind"].name]
            trigger["condition"] = condition
        elif row.get("unavailable"):
            raise ValidationError(_("Choose an available field or remove this trigger."))
        triggers.append(trigger)
    return validate_triggers(triggers, form.catalog)
