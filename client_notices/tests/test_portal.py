from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client as Browser
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from client_notices import services
from client_notices.models import Acknowledgement
from client_notices.selectors import today
from clients.models import Client, ClientSite, PortalAccess

from .factories import post_notice

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def safe_settings(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def manager():
    manager = User.objects.create_user("notices-manager", "notices-manager@example.invalid")
    manager.groups.add(Group.objects.get_or_create(name="admin")[0])
    return manager


@pytest.fixture
def reader():
    organization = Client.objects.create(name="Example League", account_number="EXLEAGUE")
    return User.objects.create_user(
        "league-reader", "league-reader@example.invalid", client=organization
    )


@pytest.fixture
def portal(client, reader):
    client.force_login(reader)
    return client


def detail_url(notice):
    return reverse("portal:notice", args=[notice.pk])


def list_page(portal):
    return portal.get(reverse("portal:notices"))


def test_home_and_list_expose_only_current_notices_and_count_pending(portal, reader, manager):
    current = post_notice(manager, client=reader.client, title="Desk hours")
    optional = post_notice(
        manager, client=reader.client, title="Office repainting", requires_acknowledgement=False
    )
    future = post_notice(
        manager, client=reader.client, title="Future hours", starts_on=today() + timedelta(days=1)
    )
    past = timezone.now() - timedelta(days=2)
    expired = post_notice(
        manager, client=reader.client, title="Expired hours", happened_at=past, ends_on=today(past)
    )
    withdrawn = post_notice(manager, client=reader.client, title="Withdrawn hours")
    services.withdraw(manager, withdrawn, reason="Plans changed.")
    other = Client.objects.create(name="Example Society", account_number="EXSOCIETY")
    User.objects.create_user("other-reader", "other-reader@example.invalid", client=other)
    outside = post_notice(manager, client=other, title="Other hours")

    for response in (portal.get(reverse("portal:home")), list_page(portal)):
        assert response.status_code == 200
        assert response.context["pending_notice_count"] == 1
        for shown in (current, optional):
            assert shown.title.encode() in response.content
            assert detail_url(shown).encode() in response.content
            assert shown.body.encode() not in response.content
        for hidden in (future, expired, withdrawn, outside):
            assert hidden.title.encode() not in response.content
            assert detail_url(hidden).encode() not in response.content

    for hidden in (future, expired, withdrawn, outside):
        assert portal.get(detail_url(hidden)).status_code == 404
        assert portal.post(detail_url(hidden)).status_code == 404
    assert not Acknowledgement.objects.exists()


def test_the_portal_submit_is_csrf_protected_and_records_one_acknowledgement(reader, manager):
    another = User.objects.create_user(
        "second-reader", "second-reader@example.invalid", client=reader.client
    )
    notice = post_notice(
        manager,
        client=reader.client,
        title="Sample label revision",
        body="The label example uses <em>plain text</em>.",
        ends_on=today(),
    )
    browser = Browser(enforce_csrf_checks=True)
    browser.force_login(reader)
    url = detail_url(notice)
    opened = browser.get(url)
    assert opened.status_code == 200
    assert (
        "private" in opened.headers["Cache-Control"]
        and "no-store" in opened.headers["Cache-Control"]
    )
    assert b"&lt;em&gt;plain text&lt;/em&gt;" in opened.content
    assert b">Acknowledge notice</button>" in opened.content
    assert another.email.encode() not in opened.content
    assert manager.email.encode() not in opened.content
    assert not Acknowledgement.objects.exists()  # opening alone records nothing
    assert browser.post(url).status_code == 403

    token = opened.cookies["csrftoken"].value
    for _ in range(2):
        posted = browser.post(url, HTTP_X_CSRFTOKEN=token, follow=True)
        assert posted.redirect_chain == [(url, 302)]
        assert b"Notice acknowledged." in posted.content
        assert b">Acknowledge notice</button>" not in posted.content
        assert b"Recorded <time " in posted.content
    assert list(Acknowledgement.objects.values_list("recipient__user_id", flat=True)) == [reader.pk]
    assert list_page(browser).context["pending_notice_count"] == 0

    browser.force_login(another)
    assert list_page(browser).context["pending_notice_count"] == 1
    assert b">Acknowledge notice</button>" in browser.get(url).content


def test_a_notice_without_a_request_cannot_be_acknowledged(portal, reader, manager):
    notice = post_notice(manager, client=reader.client, requires_acknowledgement=False)
    response = portal.post(detail_url(notice))
    assert response.status_code == 422
    assert b"This notice does not ask for acknowledgement." in response.content
    assert b">Acknowledge notice</button>" not in response.content
    assert not Acknowledgement.objects.exists()


@pytest.mark.parametrize("change", ["lose_grant", "expire_grant", "deactivate_site", "move"])
def test_prior_access_does_not_keep_a_site_notice_visible(portal, reader, manager, change):
    site = ClientSite.objects.create(client=reader.client, name="Example entrance", code="ENT")
    grant = PortalAccess.objects.create(user=reader, client=reader.client)
    grant.sites.add(site)
    notice = post_notice(manager, site=site)
    url = detail_url(notice)
    assert portal.get(url).status_code == 200

    if change == "lose_grant":
        grant.sites.clear()
    elif change == "expire_grant":
        grant.ends_at = timezone.now() - timedelta(days=1)
        grant.save(update_fields=["ends_at"])
    elif change == "deactivate_site":
        site.is_active = False
        site.save(update_fields=["is_active"])
    else:
        reader.client = Client.objects.create(name="New League", account_number="NEWLEAGUE")
        reader.changed_by = manager
        reader.save(update_fields=["client"])
    assert list_page(portal).context["pending_notice_count"] == 0
    assert portal.get(url).status_code == 404
    assert portal.post(url).status_code == 404
    assert not Acknowledgement.objects.exists()


def test_an_account_added_after_posting_never_inherits_a_notice(client, reader, manager):
    notice = post_notice(manager, client=reader.client)
    newcomer = User.objects.create_user(
        "reader-late", "reader-late@example.invalid", client=reader.client
    )
    client.force_login(newcomer)
    assert b"No current notices" in list_page(client).content
    assert client.get(detail_url(notice)).status_code == 404
    assert client.post(detail_url(notice)).status_code == 404


def test_a_deactivated_account_cannot_open_or_acknowledge_a_notice(portal, reader, manager):
    notice = post_notice(manager, client=reader.client)
    reader.is_active = False
    reader.save(update_fields=["is_active"])
    for response in (
        list_page(portal),
        portal.get(detail_url(notice)),
        portal.post(detail_url(notice)),
    ):
        assert response.status_code == 302
        assert reverse("account_login") in response.headers["Location"]
    assert not Acknowledgement.objects.exists()


def test_staff_are_refused_the_client_portal(client, reader, manager):
    notice = post_notice(manager, client=reader.client)
    client.force_login(manager)
    assert list_page(client).status_code == 403
    assert client.get(detail_url(notice)).status_code == 403
    assert client.post(detail_url(notice)).status_code == 403


def test_home_caps_the_preview_and_the_list_paginates_without_capping_the_count(
    portal, reader, manager
):
    notices = [
        post_notice(manager, client=reader.client, title=f"Opening hours week {i}")
        for i in range(1, 27)
    ]
    home = portal.get(reverse("portal:home"))
    assert [row.notice for row in home.context["latest_notices"]] == notices[-5:][::-1]
    assert home.context["pending_notice_count"] == 26
    listed = list_page(portal)
    assert [row.notice for row in listed.context["page_obj"]] == notices[1:][::-1]
    assert listed.context["pending_notice_count"] == 26
    page_two = portal.get(reverse("portal:notices"), {"page": 2})
    assert [row.notice for row in page_two.context["page_obj"]] == notices[:1]
    assert page_two.context["pending_notice_count"] == 26
