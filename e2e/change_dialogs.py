"""Exercise change control for a draft, an approval and an open CAPA action."""

from django.urls import reverse


def change_surfaces() -> dict[str, dict[str, str]]:
    from documents.changes.models import ChangeRecord, ChangeState
    from nonconformance.models import CapaAction, CapaActionState, CapaStatus

    draft = ChangeRecord.objects.get(state=ChangeState.DRAFT)
    approved = ChangeRecord.objects.get(state=ChangeState.APPROVED)
    action = (
        CapaAction.objects.filter(state=CapaActionState.OPEN)
        .exclude(capa__status=CapaStatus.CLOSED)
        .earliest("pk")
    )

    def url(route, *args):
        name = f"documents:changes:{route}"
        return name, reverse(name, args=args)

    return {
        "demo_supervisor": dict(
            [
                url("create"),
                url("from-action", action.capa_id, action.pk),
                url("edit", draft.pk),
                url("approve", draft.pk),
                url("close", approved.pk),
                url("withdraw", draft.pk),
            ]
        )
    }
