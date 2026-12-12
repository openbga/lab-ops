"""Round 1. Ordinary visits and saves with synthetic staff, former staff and portal readers."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from core.modules import set_enabled
from documents.models import Review, ReviewOutcome
from documents.tests.conftest import signed_submission

from .conftest import PASSWORD, grant
from .test_review_pages import detail_url, period_url, review_url, reviews_table, text_of
from .test_reviews import at, fresh, in_effect, new_document, review, set_period

pytestmark = pytest.mark.django_db


@pytest.fixture
def records(module_on, lead, director, team, pdf):
    yesterday = timezone.localdate() - timedelta(days=1)
    with at(yesterday):
        document = new_document(lead, team, number="SOP-R1-READ")
        first = in_effect(lead, director, document, pdf, day=yesterday)
        set_period(lead, document, 3, reason="Quarterly operating cycle.")
        review(director, document, first, note="Previous instructions confirmed.")
    current = in_effect(lead, director, document, pdf, label="2")
    review(director, document, current, ReviewOutcome.REVISION_NEEDED, "Update the diagram.")
    return fresh(document), current


def account(request, name):
    if name == "anonymous":
        return None
    make = request.getfixturevalue("make_user")
    if name == "inactive":
        return make("inactive", "supervisor", is_active=False)
    if name == "account_manager":
        return make("representative", "account_manager")
    if name == "ended":
        user = grant(make("former-approver", "technical"), "approve_procedures")
        CapabilityEnd.objects.create(
            user=user,
            permission=user.user_permissions.get(codename="approve_procedures"),
            ends_at=timezone.now() - timedelta(days=1),
        )
        return user
    if name == "no_role":
        return grant(request.getfixturevalue(name), "approve_procedures")
    return request.getfixturevalue(name)


# Expected reads of (list/detail, period form, procedure review form).
AUDIENCES = (
    ("anonymous", 302, 302, 302),
    ("inactive", 302, 302, 302),
    ("portal", 403, 403, 403),
    ("no_role", 403, 403, 403),
    ("agent", 200, 403, 404),
    ("account_manager", 200, 403, 404),
    ("tech", 200, 403, 404),
    ("ended", 200, 403, 404),
    ("policy_approver", 200, 403, 404),
    ("lead", 200, 200, 403),
    ("admin", 200, 200, 403),
    ("director", 200, 403, 200),
)


def addresses(document, version):
    return (
        reverse("documents:list") + "?show=due",
        detail_url(document),
        period_url(document),
        review_url(document, version),
    )


def period_data(revision):
    return {"expected_revision": revision, "review_months": 6, "reason": "Semiannual cycle."}


def review_data(revision):
    return {
        "expected_revision": revision,
        "outcome": ReviewOutcome.NO_CHANGE,
        "note": "Checked both pages.",
        "confirm_password": PASSWORD,
    }


@pytest.mark.parametrize(("name", "read", "period", "sign"), AUDIENCES)
def test_review_addresses_by_audience(request, client, records, name, read, period, sign):
    document, version = records
    user = account(request, name)
    if user is not None:
        client.force_login(user)
    list_url, detail, edit, signing = addresses(document, version)
    for url, expected in ((list_url, read), (detail, read), (edit, period), (signing, sign)):
        for method in ("get", "head"):
            response = getattr(client, method)(url)
            assert response.status_code == expected, (name, method, url)
            if method == "head":
                assert response.content == b""
            elif expected == 200 and url == list_url:
                assert document.number in text_of(response)
                assert "Revision needed" in text_of(response)
            elif expected == 200 and url == detail:
                table = reviews_table(response)
                sees_history = period == 200 or sign == 200
                assert "Update the diagram." in table
                assert ("Previous instructions confirmed." in table) == sees_history
                page = text_of(response)
                assert "Every 3 months" in page
                assert (f'href="{edit}"' in page) == (period == 200)
                assert (f'href="{signing}"' in page) == (sign == 200)
                assert ('id="history-heading"' in page) == sees_history
                if sees_history:
                    history = page.split('id="history-heading"', 1)[1]
                    assert "Quarterly operating cycle." in history
                    assert "Version 1, no change needed" in history
                    assert "Version 2, revision needed" in history
                    assert "Update the diagram." not in history
                    assert "Previous instructions confirmed." not in history

    # Submit complete, current forms. The two read pages have no document mutation.
    revision = document.revision
    for url in (list_url, detail):
        assert client.post(url).status_code == read
    assert fresh(document).revision == revision
    changed = client.post(edit, period_data(revision))
    assert changed.status_code == (302 if period == 200 else period)
    document.refresh_from_db()
    assert document.review_months == (6 if period == 200 else 3)
    assert document.revision == revision + (period == 200)
    payload = review_data(document.revision)
    if sign == 200:
        payload.update(
            signed_submission(
                client.get(signing), reason="Reviewed the document and its current version."
            )
        )
    signed = client.post(signing, payload)
    assert signed.status_code == (302 if sign == 200 else sign)
    assert Review.objects.filter(document=document).count() == 2 + (sign == 200)
    assert fresh(document).revision == revision + (period == 200) + (sign == 200)


@pytest.mark.parametrize(
    ("kind", "capability", "through_group"),
    [
        ("procedure", "approve_procedures", False),
        ("policy", "approve_policies", True),
        ("form", "approve_forms", False),
        ("external", "approve_external_documents", True),
    ],
)
def test_type_approver_reads_and_signs_own_type(
    client, kind, capability, through_group, module_on, lead, team, make_user, pdf
):
    signer = make_user("reader", "account_manager")
    if through_group:
        group = Group.objects.create(name="Designated reviewers")
        group.permissions.add(
            Permission.objects.get(content_type__app_label="accounts", codename=capability)
        )
        signer.groups.add(group)
    else:
        signer = grant(signer, capability)
    document = new_document(lead, team, doc_type=kind)
    # This approver previously approved the version. That still permits reviewing it.
    version = in_effect(lead, signer, document, pdf)
    client.force_login(signer)
    url = review_url(document, version)
    for method in ("get", "head"):
        assert getattr(client, method)(url).status_code == 200
    assert (
        client.post(
            url,
            {
                **review_data(fresh(document).revision),
                **signed_submission(
                    client.get(url), reason="Reviewed the document and its current version."
                ),
            },
        ).status_code
        == 302
    )
    written = Review.objects.get(document=document)
    assert written.sign_off.signed_by_id == signer.pk
    assert written.version_id == version.pk


@pytest.mark.parametrize("name", [row[0] for row in AUDIENCES])
def test_module_off_hides_all_four_addresses(request, client, records, admin, module_on, name):
    document, version = records
    user = account(request, name)
    if user is not None:
        client.force_login(user)
    set_enabled(
        actor=admin,
        key="documents",
        enabled=False,
        expected_revision=module_on.revision,
        reason="Pause the synthetic module.",
    )
    for url in addresses(document, version):
        for method in ("get", "head", "post"):
            assert getattr(client, method)(url).status_code == 404, (name, method, url)
    assert fresh(document).revision == document.revision
    assert Review.objects.filter(document=document).count() == 2


@pytest.mark.parametrize("change", ["switched_off", "role_removed", "grant_removed", "grant_ended"])
def test_open_review_uses_current_access_on_save(
    client, records, director, admin, module_on, change
):
    document, version = records
    client.force_login(director)
    url = review_url(document, version)
    opened = client.get(url)
    assert opened.status_code == 200
    posted = {
        **review_data(opened.context["form"]["expected_revision"].value()),
        **signed_submission(opened, reason="Reviewed the document and its current version."),
    }
    if change == "switched_off":
        set_enabled(
            actor=admin,
            key="documents",
            enabled=False,
            expected_revision=module_on.revision,
            reason="Pause for training.",
        )
        expected = 404
    elif change == "role_removed":
        director.groups.clear()
        expected = 403
    elif change == "grant_removed":
        director.user_permissions.clear()
        expected = 404
    else:
        CapabilityEnd.objects.create(
            user=director,
            permission=director.user_permissions.get(codename="approve_procedures"),
            ends_at=timezone.now() - timedelta(days=1),
        )
        expected = 404
    assert client.post(url, posted).status_code == expected
    assert fresh(document).revision == document.revision
    assert Review.objects.filter(document=document).count() == 2


@pytest.mark.parametrize("change", ["switched_off", "role_removed"])
def test_open_period_uses_current_access_on_save(client, records, lead, admin, module_on, change):
    document, _ = records
    client.force_login(lead)
    url = period_url(document)
    opened = client.get(url)
    assert opened.status_code == 200
    posted = period_data(opened.context["form"]["expected_revision"].value())
    if change == "switched_off":
        set_enabled(
            actor=admin,
            key="documents",
            enabled=False,
            expected_revision=module_on.revision,
            reason="Pause for training.",
        )
        expected = 404
    else:
        lead.groups.clear()
        expected = 403
    assert client.post(url, posted).status_code == expected
    assert fresh(document).review_months == 3
    assert fresh(document).revision == document.revision


def test_unavailable_document_and_version_addresses(client, records, lead, director, team, pdf):
    document, version = records
    other = new_document(lead, team, number="SOP-OTHER-R1")
    foreign = in_effect(lead, director, other, pdf)
    client.force_login(grant(lead, "approve_procedures"))
    # Zero is a valid route integer and no fixture record has that id.
    urls = (
        reverse("documents:detail", args=[0]),
        reverse("documents:review-period", args=[0]),
        reverse("documents:version-review", args=[0, version.pk]),
        reverse("documents:version-review", args=[document.pk, 0]),
        review_url(document, foreign),
    )
    for url in urls:
        for method in ("get", "head", "post"):
            assert getattr(client, method)(url).status_code == 404, (method, url)
    assert fresh(document).revision == document.revision
    assert Review.objects.count() == 2
