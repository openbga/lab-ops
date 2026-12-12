"""Exercise each action on the fresh demonstration's open checklist."""

from django.urls import reverse


def checklist_surfaces() -> dict[str, dict[str, str]]:
    from checklists.models import ChecklistRun, Outcome

    run = ChecklistRun.objects.get()
    result = run.results.get(outcome=Outcome.FAILED)

    def url(route, *args):
        name = f"checklists:{route}"
        return name, reverse(name, args=args)

    return {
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
