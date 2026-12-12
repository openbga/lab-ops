"""Exercise each action on the fresh demonstration's open checklist."""

from django.urls import reverse


def checklist_surfaces() -> dict[str, dict[str, str]]:
    from checklists.models import ChecklistRun, Outcome
    from checklists.onboarding import services
    from checklists.onboarding.models import OnboardingRun, Purpose, StepOutcome

    run = ChecklistRun.objects.get()
    onboarding = OnboardingRun.objects.get()
    step = onboarding.steps.get(position=1)
    # The seeded checklist stays open for assignment and recording. Finish a
    # separate checklist whose only step already has a result.
    ready = services.start(
        actor=onboarding.created_by,
        client=onboarding.client,
        expected_revision=onboarding.client.revision,
        title="Confirm contact change",
        purpose=Purpose.CHANGE,
        labels=["Review contact details"],
        assignee=onboarding.created_by,
        due_on=step.due_on,
    )
    services.record(
        actor=ready.created_by,
        run=ready,
        expected_revision=ready.revision,
        step=ready.steps.get(),
        outcome=StepOutcome.DONE,
    )
    result = run.results.get(outcome=Outcome.FAILED)

    def url(route, *args):
        name = f"checklists:{route}"
        return name, reverse(name, args=args)

    return {
        "demo_account_manager": dict(
            [
                url("onboarding-start", onboarding.client_id),
                url("onboarding-assign", onboarding.pk, step.pk),
                url("onboarding-record", onboarding.pk, step.pk),
                url("onboarding-finish", ready.pk),
                url("onboarding-cancel", onboarding.pk),
            ]
        ),
        "demo_supervisor": dict(
            [
                url("create"),
                url("retire", run.template_id),
                url("cancel", run.pk),
                url("ticket", run.pk, result.pk),
                url("nonconformance", run.pk, result.pk),
            ]
        ),
        "demo_technical": dict([url("result", run.pk, result.position), url("sign", run.pk)]),
    }
