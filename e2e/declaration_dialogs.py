"""Signed and unsigned staff declarations from the synthetic demonstration."""

from django.urls import reverse


def declaration_surfaces() -> dict[str, dict[str, str]]:
    from training.declarations.models import DeclarationAssignment, DeclarationResponse

    pending = DeclarationAssignment.objects.get(title="Dispatch impartiality")
    signed = DeclarationResponse.objects.get()

    def url(route, *args):
        name = f"training:declarations:{route}"
        return name, reverse(name, args=args)

    return {
        "demo_technical": dict([url("sign", pending.pk)]),
        "demo_supervisor": dict(
            [
                url("assign"),
                url("stop", pending.pk),
                url("review", signed.assignment_id, signed.pk),
            ]
        ),
    }
