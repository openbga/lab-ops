"""Agreement entry, review and retirement using the appropriate demonstration users."""

from django.urls import reverse


def agreement_surfaces() -> dict[str, dict[str, str]]:
    from agreements.models import Agreement, Supplier
    from desk.story import LEAD, MANAGER

    supplier = Supplier.objects.get()
    record = Agreement.objects.get(client__isnull=False)

    def url(route, *args):
        name = f"agreements:{route}"
        return name, reverse(name, args=args)

    return {
        LEAD: dict(
            [
                url("create"),
                url("edit", supplier.pk),
                url("retire", supplier.pk),
                url("supplier-create", supplier.pk),
                url("review", record.pk),
            ]
        ),
        MANAGER: dict(
            [
                url("client-create", record.client_id),
                url("change", record.pk),
                url("end", record.pk),
            ]
        ),
    }
