"""Administrator review, full-page form fallback and fresh authorization on every visit."""

from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Lab
from desk.models import ServiceRequest, Status
from desk.tests.conftest import category as category
from desk.tests.conftest import group as group
from desk.tests.conftest import make_user as make_user
from desk.tests.test_contract import new_request
from region_access.models import RegionPolicy
from retention import catalog, services

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(client, make_user):
    user = make_user("reviewer", "admin")
    client.force_login(user)
    return user


@pytest.fixture
def ticket(admin, category):
    return new_request(admin, category, subject="Keep the title off the register")


def test_statement_remains_available_without_review_access(client, ticket, make_user):
    Lab.objects.create(name="Example", record_retention_statement="Follow the example procedure.")
    client.force_login(make_user("staff", "supervisor"))
    content = client.get(reverse("record-retention")).content
    assert b"Follow the example procedure" in content
    assert b'aria-label="Review periods"' not in content
    assert b">Set review period</a>" not in content
    for name, args in (
        ("review", []),
        ("period", ["tickets"]),
        ("hold", ["tickets", ticket.pk]),
        ("release", ["tickets", ticket.pk]),
    ):
        url = reverse(f"retention:{name}", args=args)
        assert client.get(url).status_code == 403
        if name != "review":
            assert (
                client.post(url, {"expected_revision": 0, "reason": "Example"}).status_code == 403
            )
    assert services.hold_for("tickets", str(ticket.pk)) is None


def test_period_form_validates_revision_and_can_clear_the_period(client, admin):
    overview = reverse("record-retention")
    content = client.get(overview).content.decode()
    for key, label in catalog.CATEGORIES.items():
        assert label in content
        assert reverse("retention:period", args=[key]) in content
        assert reverse("retention:review", query={"category": key}) in content
    path = reverse("retention:period", args=["tickets"])
    assert client.get(path).context["form"]["expected_revision"].value() == 0
    policy = dict(amount=2, unit="months", expected_revision=0, reason="First schedule")
    missing = client.post(path, policy | {"reason": " "})
    assert "reason" in missing.context["form"].errors
    assert missing.context["form"]["amount"].value() == "2"
    assert "amount" in client.post(path, policy | {"amount": 1201}).context["form"].errors
    assert "unit" in client.post(path, policy | {"unit": ""}).context["form"].errors
    assert client.post(path, policy).url == overview
    assert b"2 months" in client.get(overview).content
    stale = client.post(path, policy | {"reason": "Keep this draft"})
    assert stale.context["form"].non_field_errors()
    assert b"Keep this draft" in stale.content
    assert b"First schedule" in stale.content
    assert (
        client.post(path, policy | {"expected_revision": 1, "amount": "", "reason": "Pause"}).url
        == overview
    )
    assert services.period_for("tickets").amount is None
    history = client.get(path).content.decode()
    assert history.index("First schedule") < history.index("Pause")
    assert admin.username in history


def test_hold_before_period_then_review_and_release(client, admin, ticket):
    review = reverse("retention:review")
    empty = client.get(review, {"mode": "", "q": ticket.number})
    assert b"No review period set" in empty.content
    assert f'href="?mode=all&amp;q={ticket.number}"' in empty.content.decode()
    params = dict(category="tickets", mode="all", source="tickets", q=ticket.number)
    report = client.get(review, params)
    assert ticket.number.encode() in report.content
    assert ticket.subject.encode() not in report.content
    assert b"Not yet" in report.content
    assert report.context["results"].page.paginator.count == 1
    assert b"Not set" in report.content
    args = ["tickets", ticket.pk]
    place = reverse(
        "retention:hold",
        args=args,
        query={"list": urlencode(params | {"next": "https://example.invalid/"})},
    )
    decision = dict(reason="Pending review", expected_revision=0)
    redirect = client.post(place, decision)
    assert urlsplit(redirect.url).path == review
    assert parse_qs(urlsplit(redirect.url).query) == {key: [value] for key, value in params.items()}
    held = client.get(redirect.url)
    assert b"On hold" in held.content
    assert b"Pending review" not in held.content
    stale = client.post(place, decision | {"reason": "Second draft"})
    assert stale.context["form"].non_field_errors() and stale.context["unavailable"]
    assert b"Second draft" in stale.content
    past = timezone.now() - timedelta(days=12)
    ServiceRequest.objects.filter(pk=ticket.pk).update(
        status=Status.CLOSED, closed_at=past, resolved_at=past
    )
    services.change_period(
        actor=admin, category="tickets", amount=3, unit="days", expected_revision=0, reason="Local"
    )
    assert ticket.number.encode() not in client.get(review).content
    assert ticket.number.encode() in client.get(review, {"mode": "held"}).content
    release = reverse("retention:release", args=args)
    assert b"Pending review" in client.get(release).content
    assert (
        client.post(release, {"reason": "Review complete", "expected_revision": 1}).status_code
        == 302
    )
    due = client.get(review)
    assert ticket.number.encode() in due.content and b"Past period" in due.content
    assert b"Review complete" in client.get(place).content
    assert b"No records on hold" in client.get(review, {"mode": "held"}).content


def test_lost_region_access_hides_history_and_prevents_changes(client, ticket):
    args = ["tickets", ticket.pk]
    place = reverse("retention:hold", args=args)
    release = reverse("retention:release", args=args)
    assert (
        client.post(place, {"reason": "Hold history text", "expected_revision": 0}).status_code
        == 302
    )
    RegionPolicy.objects.create(is_enabled=True)
    assert b">Set review period</a>" not in client.get(reverse("record-retention")).content
    period = reverse("retention:period", args=["tickets"])
    assert client.get(period).status_code == client.post(period).status_code == 403
    for path in (place, release):
        assert client.get(path).status_code == 404
        response = client.post(path, {"reason": "Late change", "expected_revision": 1})
        assert response.status_code == 404 and b"Hold history text" not in response.content
    report = client.get(reverse("retention:review"), {"mode": "held", "q": ticket.number})
    assert report.context["results"].page.paginator.count == 0
    assert b">Set review period</a>" not in report.content
    assert services.hold_for("tickets", str(ticket.pk)).held


def test_filter_errors_do_not_broaden_the_list(client, ticket):
    path = reverse("retention:review")
    assert client.get(path, {"source": "changes"}).status_code == 404
    assert client.get(path, {"category": "other"}).status_code == 404
    assert client.get(path, {"per_page": 99}).status_code == 400
    for invalid in ({"mode": "other"}, {"mode": "all", "q": "x" * 201}):
        response = client.get(path, invalid)
        assert b"These filters cannot be applied" in response.content
        assert ticket.number.encode() not in response.content
    assert b"No record types available" in client.get(path, {"category": "audit"}).content
    assert (
        b"No records match these filters"
        in client.get(path, {"mode": "all", "q": "missing"}).content
    )
    response = client.get(path, {"mode": "all", "per_page": 50, "sort": "-retained_on"})
    assert response.context["results"].page.paginator.per_page == 50
    assert response.context["sort"] == "-retained_on"
    assert b"All records" in response.content
