"""Lab eVal records in the states needed to open the shared form dialogs."""

from django.urls import reverse

from accounts.models import User
from labeval import exceptions, history, plans, release, testing
from labeval.models import ReleaseDecision, SoftwareSystem, ValidationTest
from labeval.register_forms import version_initial
from nonconformance.services import raise_nonconformance


def _system_work(system, actor):
    system.refresh_from_db(fields=["revision"])
    return {"actor": actor, "pk": system.pk, "revision": system.revision}


def _version_work(version, actor):
    return {**_system_work(version.system, actor), "version_pk": version.pk}


def _evaluation_surfaces(owner, approver):
    """Start a new version of a released system and take it through the first release signature."""
    system = SoftwareSystem.objects.get(name="Example office supply order summary")
    change = history.add_change(
        **_system_work(system, owner),
        changes="Updated export layout",
        effect="The count and item code appear in different columns.",
        reason="Assess the change to staff’s export.",
    )
    plan = history.validate_change(
        **_system_work(system, owner),
        change_pk=change.pk,
        reason="Verify that the updated export still shows the total.",
        **(version_initial(system.approved) | {"label": "2.0"}),
    )
    version = plan.version
    plan = plans.approve_plan(
        **_version_work(version, approver),
        plan_pk=plan.pk,
        password_hash=approver.password,
        shown=plans.signing_key(approver, plan),
        reason="The copied check still covers the export total.",
    )
    test = testing.add_test(
        **_version_work(version, owner),
        plan_pk=plan.pk,
        kind=ValidationTest.Kind.SCRIPTED,
        title="Check the sample order total",
        steps="Export a synthetic order with two requests for the same item.",
        expected="One row shows the combined count.",
        requirements=[plan.requirements.get()],
        reason="Check the total under the changed layout.",
    )
    run = testing.record_run(
        **_version_work(version, owner),
        plan_pk=plan.pk,
        test_pk=test.pk,
        passed=True,
        actual="The item appeared once with the expected count.",
        reason="Record the result of the planned order summary check.",
    )
    issue = exceptions.raise_exception(
        **_version_work(version, owner),
        happened="The print preview clipped the title.",
        effect="The heading needs review before use.",
        reason="Assess whether the print issue needs a use limit.",
    )
    item = release.add_item(
        **_version_work(version, owner),
        question="Has staff guidance been updated?",
        reason="Staff need to know the changed column positions.",
    )
    # Keep the exception and readiness item open for their own forms.
    decision = release.sign_release(
        **_version_work(version, owner),
        capacity=ReleaseDecision.Capacity.OWNER,
        shown=release.signing_key(owner, version),
        password_hash=owner.password,
        outcome=ReleaseDecision.Outcome.REJECTED,
        reason="The print exception and staff guidance are still open.",
    )

    version_args = (system.pk, version.pk)
    plan_args = (*version_args, plan.pk)
    test_args = (*plan_args, test.pk)
    worker_surfaces = {
        "plan-create": version_args,
        "test-add": plan_args,
        "run-add": test_args,
        "run-correct": (*test_args, run.pk),
        "exception-add": version_args,
        "exception-resolve": (*version_args, issue.pk),
        "readiness-add": version_args,
        "readiness-answer": (*version_args, item.pk),
        "release-sign": version_args,
    }
    return worker_surfaces, (*version_args, decision.pk)


def labeval_surfaces() -> dict[str, dict[str, str]]:
    """Use the fresh demo's owners and signers to open each form in an actionable state."""
    admin = User.objects.get(username="demo_admin")
    owner = User.objects.get(username="demo_technical")
    approver = User.objects.get(username="demo_supervisor")
    released = SoftwareSystem.objects.get(name="Example staff rota export")
    draft = SoftwareSystem.objects.get(name="Example training attendance export").candidate
    plan = draft.plans.get()
    requirement = plan.requirements.get()

    notice = history.add_change(
        **_system_work(released, owner),
        changes="New page header",
        effect="The export shows the week number in the header.",
        reason="Review the header before the next rota cycle.",
    )
    nonconformance = raise_nonconformance(
        actor=admin,
        title="Example rota header is hard to read",
        description="The heading on the fictional printout is too small.",
        source="other",
        severity="minor",
    )
    link = history.link_record(
        **_system_work(released, owner),
        number=nonconformance.number,
        note="Review the header before publishing the next example rota.",
    )
    evaluation_surfaces, confirmation_args = _evaluation_surfaces(owner, approver)

    draft_args = (draft.system_id, draft.pk)
    plan_args = (*draft_args, plan.pk)
    requirement_args = (*plan_args, requirement.pk)
    routes_by_actor = {
        admin.username: {
            "system-create": (),
            "system-owner": (released.pk,),
            "risk-add": (),
            "risk-retire": (draft.risk_level_id,),
            "review-interval": (released.pk,),
            "system-retire": (released.pk,),
        },
        owner.username: {
            "version-add": (released.pk,),
            "version-withdraw": draft_args,
            "plan-edit": plan_args,
            "requirement-add": plan_args,
            "requirement-edit": requirement_args,
            "requirement-remove": requirement_args,
            "change-add": (released.pk,),
            "change-waive": (released.pk, notice.pk),
            "change-validate": (released.pk, notice.pk),
            "record-link": (released.pk,),
            "record-unlink": (released.pk, link.pk),
            "review-sign": (released.pk,),
            **evaluation_surfaces,
        },
        approver.username: {
            "plan-approve": plan_args,
            "release-confirm": confirmation_args,
        },
    }
    return {
        username: {
            f"labeval:{name}": reverse(f"labeval:{name}", args=args)
            for name, args in routes.items()
        }
        for username, routes in routes_by_actor.items()
    }
