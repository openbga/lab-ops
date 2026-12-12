"""Staff notice pages and option lookups against PostgreSQL."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import User
from client_notices import services
from client_notices.models import Notice, Recipient, Withdrawal
from client_notices.selectors import today
from clients.models import Client, ClientSite
from region_access.models import RegionGrant, RegionPolicy

from .factories import post_notice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def dummy_email(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"


def _account(username, *, role=None, organization=None):
    user = User.objects.create_user(username, f"{username}@example.invalid", client=organization)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def manager(client):
    actor = _account("staff_notice_manager", role="supervisor")
    client.force_login(actor)
    return actor


@pytest.fixture
def organization():
    return Client.objects.create(name="North Orchard Office", account_number="NORTH-01")


def _draft(organization):
    return {
        "title": "Pickup schedule update",
        "body": "<Monday>\r\nThe front desk opens an hour later.",
        "starts_on": today().isoformat(),
        "ends_on": (today() + timedelta(days=2)).isoformat(),
        "requires_acknowledgement": "on",
        "client_ids": [organization.pk],
    }


def _review(client, url, values):
    response = client.post(url, values)
    assert response.status_code == 200
    assert response.context["page_title"] == "Review notice"
    return response


def test_review_keeps_wording_and_requires_rechecking_a_changed_audience(
    client, manager, organization
):
    first = _account("portal_river", organization=organization)
    url = reverse("client_notices:create")
    values = _draft(organization)
    review = _review(client, url, values)
    assert not Notice.objects.exists()
    assert review.context["recipient_count"] == 1
    assert b"&lt;Monday&gt;<br>" in review.content
    assert first.username.encode() in review.content
    submit = {**values, "token": review.context["confirmation"].initial["token"]}

    edit = client.post(url, {**submit, "step": "edit"})
    assert edit.context["page_title"] == "New client notice"
    assert edit.context["form"]["title"].value() == values["title"]
    assert edit.context["form"]["client_ids"].value() == [str(organization.pk)]
    assert not Notice.objects.exists()

    second = _account("portal_quinn", organization=organization)
    stale = client.post(url, submit)
    assert stale.context["page_title"] == "New client notice"
    assert stale.context["form"].non_field_errors()
    assert stale.context["form"]["body"].value() == values["body"]
    assert not Notice.objects.exists()

    review = _review(client, url, values)
    assert review.context["recipient_count"] == 2
    assert second.username.encode() in review.content
    submit["token"] = review.context["confirmation"].initial["token"]
    posted = client.post(url, submit)
    notice = Notice.objects.get()
    assert posted.status_code == 302
    assert posted.url == reverse("client_notices:detail", args=[notice.pk])
    assert notice.posted_by == manager
    assert notice.requires_acknowledgement
    assert set(notice.recipients.values_list("user_id", flat=True)) == {first.pk, second.pk}
    assert client.post(url, submit).context["form"].non_field_errors()
    assert Notice.objects.count() == 1


def test_review_requires_one_target_method_and_refuses_tampered_wording(
    client, manager, organization
):
    _account("portal_orchard", organization=organization)
    url = reverse("client_notices:create")
    values = _draft(organization)
    invalid = client.post(url, {**values, "organization_types": ["other"]})
    assert invalid.context["form"].non_field_errors()
    assert not Notice.objects.exists()

    review = _review(client, url, values)
    result = client.post(
        url,
        {
            **values,
            "title": "Changed wording",
            "token": review.context["confirmation"].initial["token"],
        },
    )
    assert result.context["form"].non_field_errors()
    assert not Notice.objects.exists()


def test_recipient_search_paging_and_withdrawal_preserve_history(client, manager, organization):
    member = _account("marshall", organization=organization)
    other = _account("frankie", organization=organization)
    User.objects.bulk_create(
        User(
            username=f"example-{i:02}", email=f"example-{i:02}@example.invalid", client=organization
        )
        for i in range(25)
    )
    notice = post_notice(manager, client=organization)
    services.acknowledge(member, notice)
    detail = reverse("client_notices:detail", args=[notice.pk])
    withdrawal = reverse("client_notices:withdraw", args=[notice.pk])

    first_page = client.get(detail).context["page_obj"]
    assert len(first_page) == 25
    assert first_page.paginator.count == 27
    assert first_page.has_next()
    second_page = client.get(detail, {"page": 2}).context["page_obj"]
    assert {row.user_id for row in second_page} == {member.pk, other.pk}
    acknowledged = client.get(detail, {"acknowledgement": "yes"}).context["page_obj"]
    assert [row.user_id for row in acknowledged] == [member.pk]
    no_match = client.get(detail, {"acknowledgement": "no", "q": member.username})
    assert b"No recipients match these filters" in no_match.content
    assert not no_match.context["page_obj"]
    invalid = client.get(detail, {"acknowledgement": "invalid"})
    assert b"These filters cannot be applied" in invalid.content
    assert not invalid.context["page_obj"]

    assert client.get(withdrawal).status_code == 200
    assert not Withdrawal.objects.exists()
    assert client.post(withdrawal, {"reason": " "}).context["form"]["reason"].errors
    assert not Withdrawal.objects.exists()
    submitted = client.post(withdrawal, {"reason": "Revised opening hours."})
    assert submitted.url == detail
    assert Withdrawal.objects.get(notice=notice).withdrawn_by == manager
    record = client.get(detail)
    assert not record.context["can_withdraw"]
    assert [event["title"] for event in record.context["history"]] == [
        "Notice posted",
        "Notice withdrawn",
    ]
    assert b"Revised opening hours." in record.content
    assert record.context["acknowledged_count"] == 1
    assert Recipient.objects.filter(notice=notice).count() == 27


def test_list_searches_number_title_and_status(client, manager, organization):
    _account("portal_maple", organization=organization)
    active = post_notice(manager, client=organization, title="Pickup change")
    scheduled = post_notice(
        manager, client=organization, title="Office update", starts_on=today() + timedelta(days=2)
    )
    url = reverse("client_notices:list")
    assert list(client.get(url).context["page_obj"]) == [scheduled, active]
    assert list(client.get(url, {"q": active.number.lower()}).context["page_obj"]) == [active]
    assert list(client.get(url, {"q": "office"}).context["page_obj"]) == [scheduled]
    assert list(client.get(url, {"state": "Active"}).context["page_obj"]) == [active]


def test_selection_search_and_staff_scope(client, manager, organization):
    _account("portal_harper", organization=organization)
    closed_org = Client.objects.create(name="Closed organization", is_active=False)
    site = ClientSite.objects.create(name="North Depot", code="NDEP", client=organization)
    ClientSite.objects.create(name="Closed site", client=organization, is_active=False)
    ClientSite.objects.create(name="Open site at closed organization", client=closed_org)
    notice = post_notice(manager, client=organization)
    client_lookup = reverse("lookup", args=["notice-clients"])
    site_lookup = reverse("lookup", args=["notice-sites"])
    assert client.get(client_lookup, {"q": "NORTH-01"}).json() == {
        "results": [{"value": str(organization.pk), "text": "North Orchard Office (NORTH-01)"}],
        "more": False,
    }
    assert client.get(client_lookup, {"q": "closed"}).json()["results"] == []
    assert client.get(site_lookup).json() == {
        "results": [
            {"value": str(site.pk), "text": "North Depot (NDEP) · North Orchard Office (NORTH-01)"}
        ],
        "more": False,
    }
    ClientSite.objects.bulk_create(
        ClientSite(client=organization, name=f"Synthetic site {i:02}") for i in range(22)
    )
    first = client.get(site_lookup, {"q": "synthetic"}).json()
    second = client.get(site_lookup, {"q": "synthetic", "page": 2}).json()
    assert len(first["results"]) == 20 and first["more"]
    assert len(second["results"]) == 2 and not second["more"]

    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    for actor in (
        manager,
        _account("staff_notice_reader", role="technical"),
        _account("portal_notice_reader", organization=organization),
    ):
        client.force_login(actor)
        for url in (
            client_lookup,
            site_lookup,
            reverse("client_notices:list"),
            reverse("client_notices:create"),
            reverse("client_notices:detail", args=[notice.pk]),
            reverse("client_notices:withdraw", args=[notice.pk]),
        ):
            assert client.get(url).status_code == 403
        assert (
            client.post(reverse("client_notices:create"), _draft(organization)).status_code == 403
        )
        assert (
            client.post(
                reverse("client_notices:withdraw", args=[notice.pk]),
                {"reason": "Schedule changed."},
            ).status_code
            == 403
        )

    RegionGrant.objects.create(user=manager, granted_by=manager)
    client.force_login(manager)
    assert client.get(reverse("client_notices:list")).status_code == 200
    assert client.get(site_lookup).status_code == 200
