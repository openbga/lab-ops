"""Region grants from Access review through signing and deactivation, at both widths and themes."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import make_user, sign_in
from playwright.sync_api import expect
from signing_helpers import fill_signature

from audit_review.models import AccessReview
from clients.models import Client
from locations.models import Region, RegionCountry
from region_access.services import add_grant, policy, set_policy

pytestmark = pytest.mark.django_db(transaction=True)


def test_review_region_grants(page, view):
    password = "Synthetic-only-1329"
    owner = make_user("review-director", password, "admin")
    owner.is_staff = owner.is_superuser = True
    owner.save()
    owner.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_audit_records")
    )
    person = make_user("review-assistant", password, "technical")
    region = Region.objects.create(name="Northern service")
    RegionCountry.objects.create(region=region, country="CA")
    Client.objects.create(name="Visible clinic", country="CA")
    Client.objects.create(name="Hidden clinic", country="US")
    add_grant(actor=owner, user_id=owner.pk, region_id=region.pk, reason="Manage northern users")
    add_grant(actor=owner, user_id=person.pk, region_id=region.pk, reason="Regional coverage")
    set_policy(actor=owner, is_enabled=True, expected_revision=policy().revision, reason="Review")
    sign_in(page, owner.username, password)
    for width in [360, 430] if view.phone else [1280]:
        page.set_viewport_size({"width": width, "height": 860})
        page.goto(reverse("admin:accounts_user_add"))
        expect(page.locator("#id_client")).to_contain_text("Visible clinic")
        expect(page.locator("#id_client")).not_to_contain_text("Hidden clinic")
        page.get_by_role("button", name="Help", exact=True).click()
        drawer = page.get_by_role("dialog", name="Page documentation")
        expect(drawer).to_contain_text("both organizations")
        drawer.get_by_role("button", name="Close documentation").click()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        for route, args in (
            ("access_review:accounts", []),
            ("access_review:review-create", []),
            ("admin:accounts_user_deactivate", [person.pk]),
        ):
            page.goto(reverse(route, args=args))
            expect(page.locator("main")).to_contain_text("Regional coverage")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            if route == "access_review:accounts":
                page.get_by_role("button", name="Help", exact=True).click()
                drawer = page.get_by_role("dialog", name="Page documentation")
                expect(drawer).to_contain_text("Region access")
                drawer.get_by_role("button", name="Close documentation").click()

    page.goto(reverse("access_review:review-create"))
    for decision in page.locator("fieldset.vr-decision").all():
        choice = "Remove" if "Regional coverage" in decision.inner_text() else "Keep"
        decision.get_by_label(choice, exact=True).check()
    fill_signature(page, owner.username, password)
    page.get_by_role("button", name="Sign access review", exact=True).click()
    expect(page.locator(".vr-review-removal")).to_contain_text("Northern service")
    assert AccessReview.objects.get().removals == 1
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not page.console_errors
