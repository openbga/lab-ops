"""Keep new operational reads behind the ticket selectors.

The exceptions below perform a specific creation, lock, maintenance task or synthetic seed.
They are named by function so adding a read to another function in the same file still fails.
"""

import ast
from pathlib import Path

from django.apps import apps
from django.conf import settings

ALLOWED = {
    # Audience decisions and a lock which tests the same scope before and after waiting.
    "desk/selectors.py": {
        "_staff_scope",
        "contact_ticket",
        "emergency_requests",
        "reads_ticket",
        "locked_in_scope",
    },
    "desk/portal_scope.py": {"portal_requests", "portal_audience"},
    # Each inbound connection is scoped to current organizations, sites and categories.
    # The lock takes only IDs from that scope and rechecks it after every wait.
    "inbound/services.py": {"tickets"},
    "inbound/tickets.py": {"locked_tickets"},
    # Transaction ownership, creation, locks inside a scoped bulk change, and returning a
    # former assignee's work to the queue across all regions.
    "desk/services.py": {
        "created_in_current_transaction",
        "create_request",
        "_bulk_requests",
        "validate_duplicate",  # Never allow a chain, even if the first link is hidden.
        "open_assignments",
        "close_resolved_automatically",
    },
    # Existence of a patient answer on a ticket already opened, in a single statement.
    "desk/emergency.py": {"has_hidden_patient_information"},
    # Scheduled jobs work across regions. Notice preparation checks each intended recipient.
    "desk/jobs.py": {"_candidates"},
    "desk/notifications.py": {"hold_ticket_notice"},
    "routing/timers.py": {"_candidates", "_run_ticket"},
    # Facts are a projection of one ticket held by the caller, never a staff lookup.
    "routing/facts.py": {"_saved"},
    "service_levels/jobs.py": {"_notice_request"},
    "approvals/reminders.py": {"_notice_attempt"},
    # A missed pickup is recorded even with no eligible reader. The job locks the ticket
    # before its occurrence and checks staff access both when queuing and when sending.
    "pickups/escalation.py": {"_escalate"},
    # A team with unfinished work anywhere cannot change its performing laboratory.
    "teams/services.py": {"update_team"},
    "desk/story.py": {"_fresh", "tell"},
    "internal_audits/seed.py": {"_story_ticket"},
    "nonconformance/seed.py": {"seed_records"},
    # Background counts span the organization. A recount locks the contributing
    # tickets before the reader's own scope and the threshold are checked again.
    "nonconformance/trends.py": {"_ticket_groups", "_locked_tickets"},
}
REVERSE_RELATIONS = {
    "requests",
    "assigned_requests",
    "created_requests",
    "follow_ups",
    "duplicates",
}


def direct_reads(source):
    tree = ast.parse(source)
    aliases = {"ServiceRequest"}
    for node in ast.walk(tree):
        if isinstance(node, ast.alias) and node.name == "ServiceRequest" and node.asname:
            aliases.add(node.asname)

    def name(node):
        return getattr(node, "id", getattr(node, "attr", ""))

    def visit(node, function=""):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        # An empty queryset (for example an invalid filter) can return no records.
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "none"
            and name(node.value) == "objects"
        ):
            return
        if isinstance(node, ast.Attribute) and (
            (
                node.attr in {"objects", "_base_manager", "_default_manager"}
                and name(node.value) in aliases
            )
            or node.attr in REVERSE_RELATIONS
        ):
            yield function, node.lineno
        if isinstance(node, ast.Call) and node.args:
            if (
                name(node.func) in {"get_object_or_404", "get_list_or_404"}
                and name(node.args[0]) in aliases
            ):
                yield function, node.lineno
            if (
                name(node.func) == "Count"
                and getattr(node.args[0], "value", None) in REVERSE_RELATIONS
            ):
                yield function, node.lineno
        for child in ast.iter_child_nodes(node):
            yield from visit(child, function)

    return visit(tree)


def test_staff_pages_read_tickets_through_scope_helpers():
    root = Path(settings.BASE_DIR)
    violations = []
    for app in apps.get_app_configs():
        directory = Path(app.path)
        if directory.parent != root:
            continue
        for path in directory.rglob("*.py"):
            if {"tests", "migrations"} & set(path.relative_to(directory).parts):
                continue
            relative = path.relative_to(root).as_posix()
            for function, line in direct_reads(path.read_text()):
                if function not in ALLOWED.get(relative, ()):
                    violations.append(f"{relative}:{line} in {function}")
    assert not violations, "Use desk.selectors for ticket reads: " + ", ".join(violations)
