"""Owner choices use the same live register access as the staff pages."""

import pytest
from django.urls import reverse

from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


def test_owner_search_and_indicator_link_follow_all_region_access(
    client, lead, admin, agent, portal, module_on
):
    url = reverse("lookup", args=["indicator-owners"])
    for denied in (agent, portal):
        client.force_login(denied)
        assert client.get(url).status_code == 403
    client.force_login(lead)
    assert {option["value"] for option in client.get(url).json()["results"]} == {
        str(lead.pk),
        str(admin.pk),
    }
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    assert client.get(url).status_code == 403
    RegionGrant.objects.create(user=lead, granted_by=admin)
    assert [option["value"] for option in client.get(url).json()["results"]] == [str(lead.pk)]
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert client.get(url).status_code == 404
