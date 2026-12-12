"""Summaries and sample outcomes. Never read filled forms or ticket data here."""

from django.core.exceptions import PermissionDenied

from core.lookups import role_holders, staff_label
from decision_tables.approvers import (
    eligible_users,
    has_approver,
    has_unstaffed_rows,
    lookup,
)
from request_forms.services import require_setup
from routing.conditions import describe_conditions, matches

from .setup import EVERY_TICKET, MAX_STEPS, catalog_for, may_edit


def _direct(actor_choices, people, team):
    listed = list(actor_choices.filter(pk__in=people).order_by("username"))
    labels = [staff_label(user) for user in listed]
    staffed = bool(labels)
    if team:
        labels.append(team.name)
        staffed |= team.is_active and actor_choices.filter(team_memberships__team=team).exists()
    if len(listed) < len(people):
        labels.append("Unavailable account")
    return ", ".join(labels), staffed


def plan(actor, template, *, trial=False):
    require_setup(actor)
    steps = (
        template.approval_steps.select_related(
            "team", "table__current_version", "calendar", "amount_field"
        )
        .prefetch_related("people")
        .order_by("-active", "position", "pk")
    )
    if trial:
        steps = steps.filter(active=True)
    result = []
    catalog = catalog_for(actor, template) if steps else {}
    active = 0
    limited = False
    for step in steps:
        active += int(step.active)
        if not may_edit(actor, step):
            if trial:
                raise PermissionDenied
            result.append({"step": step, "limited": True})
            limited |= step.active
            continue
        people = [person.pk for person in step.people.all()]
        dormant = step.preset and not (
            step.client_approval or people or step.team_id or step.table_id
        )
        if step.client_approval:
            labels, staffed = "Client organization", True  # Eligibility depends on the live ticket.
        elif step.table_id:
            labels = f"{step.table.name} · Version {step.table.current_version.number}"
            staffed = trial or not has_unstaffed_rows(step.table)
        else:
            labels, staffed = _direct(eligible_users(template), people, step.team)
        result.append(
            {
                "step": step,
                "criteria": describe_conditions(step.conditions or EVERY_TICKET, catalog),
                "dormant": dormant,
                "labels": labels,
                "unstaffed": not dormant and not staffed,
            }
        )
    return {
        "rows": result,
        "active": active,
        "can_add": active < MAX_STEPS,
        "can_try": bool(active and not limited),
        "catalog": catalog,
    }


def try_steps(template, rows, facts):
    asking = False
    for item in rows:
        step = item["step"]
        if item["dormant"]:
            item["result"] = "Dormant"
            continue
        if step.conditions and not matches(step.conditions, facts):
            item["result"] = "Not needed"
            item["note"] = "Conditions did not match."
            continue
        if step.table_id:
            version = step.table.current_version
            row = lookup(version, facts)
            if not row:
                item["result"] = "Not needed"
                item["note"] = "No matching row."
                continue
            labels, _ = _direct(role_holders(), row.approver_ids, row.team)
            item["note"] = f"Version {version.number} · Row {row.number}"
            item["labels"] = labels
            item["unstaffed"] = not has_approver(template, row)
        item["result"] = "Ask after earlier approvals" if asking else "Ask first"
        item["needed"] = True
        asking = True
    return rows
