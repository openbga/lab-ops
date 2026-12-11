"""Exercise the staff URLs using real linked data, including requests made by partials."""

import pytest
from django.urls import reverse

from core.models import AccessRecord, LabModule
from desk import emergency, saved_views
from desk.models import EmergencyAccess, ServiceRequest, ViewSharing
from desk.selectors import openable_requests
from jobs.models import Notice
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy

from . import test_emergency_restricted as cases
from .test_contract import new_request

pytestmark = pytest.mark.django_db

# The existing synthetic ticket has a patient answer, a person link and a portal author.
make_user = cases.make_user
catalog = cases.catalog
group = cases.group
logistics = cases.logistics
pickup_category = cases.pickup_category
pickup = cases.pickup
clinic = cases.clinic
portal_user = cases.portal_user
capable = cases.capable
lis = cases.lis
restricted = cases.restricted
eligible = cases.eligible
supervisor = cases.supervisor
reviewer = cases.reviewer


def test_a_ticket_outside_the_region_answers_as_missing_everywhere(
    client,
    supervisor,
    restricted,
    capable,
):
    ticket, answer, link = restricted
    attachment = cases.with_file(capable, ticket)
    cases.grant(supervisor, "view_patient_information")
    cases.grant(supervisor, "use_emergency_access")
    region = Region.objects.create(name="Other region")
    RegionGrant.objects.create(granted_by=supervisor, user=supervisor, region=region)
    RegionPolicy.objects.create(is_enabled=True)
    LabModule.objects.create(key="nonconformance", is_enabled=True)
    client.force_login(supervisor)

    pages = {
        f"desk:{name}": [ticket.pk]
        for name in (
            "request-detail",
            "request-history",
            "request-access",
            "request-assign",
            "request-country",
            "request-properties",
            "request-status",
            "request-emergency",
            "request-emergency-open",
            "complaint-mark",
            "complaint-decision",
            "complaint-review",
            "complaint-record",
        )
    }
    pages.update(
        {
            "desk:entry-withdraw": [ticket.pk, attachment.entry_id],
            "attachments:download": [attachment.pk],
            "attachments:withdraw": [attachment.pk],
            "request_details:edit": [ticket.number],
            "link_records:request-link-add": [ticket.pk],
            "link_records:attachment-remove": [link.pk],
            "link_records:link-detail": [link.link_id],
            "link_records:link-edit": [link.link_id],
            "nonconformance:from-ticket": [ticket.pk],
        }
    )
    for name, args in pages.items():
        url = reverse(name, args=args)
        assert client.get(url).status_code == 404, name
        assert client.get(url, HTTP_HX_REQUEST="true").status_code == 404, name

    posts = {
        "desk:request-take": [ticket.pk],
        "desk:request-entry": [ticket.pk],
        "desk:request-assign": [ticket.pk],
        "desk:request-country": [ticket.pk],
        "desk:request-emergency-open": [ticket.pk],
        "desk:request-emergency": [ticket.pk],
        "request_details:reveal": [answer.pk],
        "link_records:attachment-reveal": [link.pk],
        "link_records:attachment-shown": [link.pk],
    }
    for name, args in posts.items():
        url = reverse(name, args=args)
        response = client.post(
            url, {"reason": "other", "explanation": "Synthetic"}, HTTP_HX_REQUEST="true"
        )
        assert response.status_code == 404, name
    assert not AccessRecord.objects.filter(account=supervisor).exists()
    assert not EmergencyAccess.objects.exists()
    assert cases.OFFER not in cases.find(client, ticket.number).content.decode()
    assert ticket.number not in cases.find(client, cases.SUBJECT).content.decode()
    with pytest.raises(ServiceRequest.DoesNotExist):
        cases.opened(supervisor, ticket)


def test_a_use_in_force_never_carries_access_across_regions(
    client,
    restricted,
    eligible,
    supervisor,
    reviewer,
    capable,
):
    ticket, _, _ = restricted
    region = Region.objects.create(name="Dispatch area")
    ServiceRequest.objects.filter(pk=ticket.pk).update(region=region)
    for person in (eligible, supervisor, reviewer):
        RegionGrant.objects.create(user=person, region=region, granted_by=supervisor)
    RegionPolicy.objects.create(is_enabled=True)
    use = cases.opened(eligible, ticket)
    notices = Notice.objects.filter(topic=emergency.TOPIC, object_id=use.pk)
    # The reviewer lacks the restricted category's team. The other supervisor is outside.
    assert list(notices.values_list("recipient_id", flat=True)) == [supervisor.pk]
    assert emergency.prepare_emergency_notice(notices.get()) is not None
    client.force_login(eligible)
    assert client.get(cases.detail_url(ticket)).status_code == 200
    visible = openable_requests(eligible)
    ServiceRequest.objects.filter(pk=ticket.pk).update(region=None)
    assert not visible.exists()
    assert emergency.open_grant(eligible, ticket.pk) is None
    assert client.get(cases.detail_url(ticket)).status_code == 404
    assert client.get(cases.open_url(ticket)).status_code == 404
    assert emergency.prepare_emergency_notice(notices.get()) is None
    assert AccessRecord.objects.get(account=eligible).emergency_use_id == use.pk


def test_each_reader_sees_their_share_of_a_saved_view_and_the_portal_is_unchanged(
    client,
    supervisor,
    eligible,
    portal_user,
    pickup_category,
):
    region = Region.objects.create(name="Northern")
    RegionCountry.objects.create(region=region, country="CA")
    RegionGrant.objects.create(user=eligible, region=region, granted_by=supervisor)
    RegionGrant.objects.create(user=supervisor, region=None, granted_by=supervisor)
    regional = new_request(supervisor, pickup_category, country="CA")
    other = new_request(portal_user, pickup_category)
    view = saved_views.create_view(
        actor=supervisor,
        name="All active",
        shared_with=ViewSharing.EVERYONE,
        params={"view": "all", "status": "active"},
    )
    RegionPolicy.objects.create(is_enabled=True)
    for person in (supervisor, eligible):
        client.force_login(person)
        page = client.get(reverse("desk:request-list"), {"saved": view.pk, **view.filters})
        assert page.status_code == 200
        assert regional.number in page.content.decode()
        assert (other.number in page.content.decode()) is (person == supervisor)
    client.force_login(portal_user)
    assert client.get(reverse("portal:request-detail", args=[other.number])).status_code == 200
