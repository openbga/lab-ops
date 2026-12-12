"""Open each equipment form on synthetic records in the same state as a normal user."""

from django.urls import reverse


def equipment_surfaces() -> dict[str, dict[str, str]]:
    from accounts.models import User
    from equipment.models import Asset
    from nonconformance import services
    from nonconformance.models import Nonconformance, Status

    asset = Asset.objects.get(tag="DISP-01")
    event = asset.events.get()
    nc = Nonconformance.objects.filter(status=Status.OPEN).earliest("pk")
    link = services.link_equipment(
        actor=User.objects.get(username="demo_admin"),
        nc=nc,
        expected_revision=nc.revision,
        equipment=asset.tag,
        reason="Record the dispatch office equipment involved in the incident.",
    )

    def url(route, *args):
        name = f"equipment:{route}"
        return name, reverse(name, args=args)

    return {
        "demo_admin": dict(
            [
                url("create"),
                url("edit", asset.pk),
                url("retire", asset.pk),
                url("link", nc.pk),
                url("unlink", nc.pk, link.pk),
            ]
        ),
        "demo_technical": dict([url("record", asset.pk), url("correct", asset.pk, event.pk)]),
    }
