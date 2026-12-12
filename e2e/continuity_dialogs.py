"""Open every disruption or exercise form on the demonstration records."""

from django.urls import reverse


def continuity_surfaces() -> dict[str, dict[str, str]]:
    from continuity.models import Disruption, Exercise

    return {
        "demo_supervisor": {
            "continuity:create": reverse("continuity:create"),
            "continuity:edit": reverse("continuity:edit", args=[Disruption.objects.get().pk]),
            "continuity:exercise-create": reverse("continuity:exercise-create"),
            "continuity:exercise-edit": reverse(
                "continuity:exercise-edit", args=[Exercise.objects.get().pk]
            ),
        },
    }
