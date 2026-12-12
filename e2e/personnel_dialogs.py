"""Personnel forms for the administrator and the assigned supervisor."""

from django.urls import reverse


def personnel_surfaces() -> dict[str, dict[str, str]]:
    from training.personnel.models import Credential

    credential = Credential.objects.get()

    def url(route):
        name = f"training:personnel:{route}"
        args = [credential.person_id]
        if route in ("edit", "withdraw"):
            args.append(credential.pk)
        return name, reverse(name, args=args)

    return {
        "demo_admin": dict([url("supervisor")]),
        "demo_supervisor": dict(url(route) for route in ("position", "create", "edit", "withdraw")),
    }
