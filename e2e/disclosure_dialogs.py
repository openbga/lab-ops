"""Private disclosure form dialogs on a seeded accounting ticket."""

from django.urls import reverse


def disclosure_surfaces() -> dict[str, dict[str, str]]:
    from privacy.models import Disclosure

    disclosure = Disclosure.objects.filter(replacement=None).earliest("pk")
    return {
        "demo_supervisor": {
            "privacy:disclosure-add": reverse(
                "privacy:disclosure-add", args=[disclosure.ticket_id]
            ),
            "privacy:disclosure-correct": reverse(
                "privacy:disclosure-correct", args=[disclosure.pk]
            ),
        }
    }
