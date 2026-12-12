"""Manager editing and staff completion of the example action."""

from django.urls import reverse


def management_surfaces() -> dict[str, dict[str, str]]:
    from management_reviews.models import Action

    action = Action.objects.get()

    def url(route, pk=None):
        name = f"management_reviews:{route}"
        return name, reverse(name, args=[pk] if pk else ())

    return {
        "demo_supervisor": dict(
            [
                url("create"),
                url("edit", action.review_id),
                url("action-add", action.review_id),
                url("action-edit", action.pk),
                url("action-withdraw", action.pk),
            ]
        ),
        "demo_technical": dict([url("action-complete", action.pk)]),
    }
