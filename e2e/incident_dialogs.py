"""The demonstration supervisor has the explicit patient information grant."""

from django.urls import reverse


def incident_surfaces():
    from privacy.models import Incident

    return {
        "demo_supervisor": {
            "privacy:incident-create": reverse("privacy:incident-create"),
            "privacy:incident-update": reverse(
                "privacy:incident-update", args=[Incident.objects.first().pk]
            ),
        }
    }
