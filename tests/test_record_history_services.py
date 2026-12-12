"""Keep public mutation services behind the same runtime audit guard.

The ordinary module suites exercise this registry, including nested workflows. A service
that saves changed state without a matching event fails *in* its transaction (demonstrated
with an omitted bulk-update event in test_record_history.py). A new public writer cannot
quietly bypass that check. The separate ticket-form reader uses its immutable value chain.
"""

import ast
import inspect
from importlib import import_module

import pytest

# Every acting_change / atomic service in these modules changes quality records.
# Export, seed and display code have separate policies and are not on this list.
SERVICES = (
    "agreements.services",
    "agreements.suppliers",
    "checklists.onboarding.services",
    "checklists.records",
    "checklists.schedule",
    "checklists.services",
    "checklists.signing",
    "continuity.services",
    "core.change_reasons",
    "core.signing_policy",
    "documents.changes.services",
    "documents.changes.signing",
    "documents.reading",
    "documents.services",
    "internal_audits.assessment_links",
    "internal_audits.assessment_services",
    "internal_audits.programme_services",
    "internal_audits.services",
    "labeval.exceptions",
    "labeval.history",
    "labeval.plans",
    "labeval.register",
    "labeval.release",
    "labeval.testing",
    "equipment.services",
    "management_reviews.services",
    "nonconformance.capa_services",
    "nonconformance.indicators",
    "nonconformance.proficiency",
    "nonconformance.proficiency_signing",
    "nonconformance.recurrence",
    "nonconformance.risks",
    "nonconformance.services",
    "nonconformance.trends",
    "training.declarations.services",
    "training.declarations.signing",
    "training.personnel.services",
)
# Work already inside the caller's transaction and locks.
SCHEDULED_OR_NESTED = {
    "checklists.schedule": {"_generate"},
    "documents.reading": {"_ask"},
    "nonconformance.trends": {"count_rule"},
}
# These helpers do not open independent transactions. The existing root is
# tracked by the service that holds the lock. The settings row is a default.
HELPERS = {
    "documents.changes.services": {"save_change"},
    "training.declarations.services": {"save_change"},
    "nonconformance.recurrence": {"start_watch", "end_watch", "mark"},
    "internal_audits.services": {"current_settings"},
}


def _writes(node):
    for call in ast.walk(node):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        method = call.func.attr
        if (
            method
            in {
                "create",
                "save",
                "delete",
                "get_or_create",
                "update_or_create",
                "bulk_create",
                "bulk_update",
            }
            or method == "update"
            and ".objects" in ast.unparse(call.func)
        ):
            return True
    return False


@pytest.mark.parametrize("name", SERVICES)
def test_public_mutations_enforce_a_matching_event(name):
    module = import_module(name)
    writers = set(SCHEDULED_OR_NESTED.get(name, ()))
    for function in ast.parse(inspect.getsource(module)).body:
        if not isinstance(function, ast.FunctionDef) or function.name.startswith("_"):
            continue
        decorators = {ast.unparse(d) for d in function.decorator_list}
        if decorators & {"transaction.atomic", "acting_change"} or (
            _writes(function) and function.name not in HELPERS.get(name, ())
        ):
            writers.add(function.name)
    assert writers
    unguarded = {
        writer
        for writer in writers
        if not getattr(getattr(module, writer), "records_history", False)
    }
    assert not unguarded, "Add the history guard under the transaction and track the locked root."


def test_new_quality_mutations_are_reviewed_for_history():
    """An atomic API added outside the registry needs an explicit history decision."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    exports_and_seeds = {"labeval.packages", "labeval.seed"}
    unregistered = set()
    for app in (
        "agreements",
        "continuity",
        "checklists",
        "checklists.onboarding",
        "equipment",
        "documents",
        "documents.changes",
        "internal_audits",
        "nonconformance",
        "labeval",
        "management_reviews",
        "training.declarations",
        "training.personnel",
    ):
        for path in root.joinpath(*app.split(".")).glob("*.py"):
            name = f"{app}.{path.stem}"
            if name in SERVICES or name in exports_and_seeds:
                continue
            for function in ast.parse(path.read_text()).body:
                if not isinstance(function, ast.FunctionDef):
                    continue
                # Links to separate work have their own events and leave the run unchanged.
                if name == "checklists.followups" and function.name in (
                    "open_ticket",
                    "open_nonconformance",
                ):
                    continue
                # Downloads log access without changing the record.
                if (
                    name in ("training.personnel.evidence", "agreements.evidence")
                    and function.name == "download"
                ):
                    continue
                decorators = {ast.unparse(d) for d in function.decorator_list}
                if decorators & {"transaction.atomic", "acting_change"}:
                    unregistered.add(f"{name}.{function.name}")
    assert not unregistered


def test_each_signing_workflow_with_a_saved_draft_checks_its_history():
    from approvals import signing
    from core import history, signing_policy
    from request_forms import record_history

    # The two reviews sign a new record. Ticket decisions pin their exact
    # answer IDs and verify them in the ticket form's own history adapter.
    assert signing.KIND in signing_policy.KIND_LABELS
    assert record_history.ADAPTERS["ticket-form"].read is not None
    kinds = signing_policy.KIND_LABELS.keys() - {"audit_review", "access_review", signing.KIND}
    assert kinds == history._SIGNING.keys()
    assert all(history.owner_module(family) for family in history._SIGNING.values())
