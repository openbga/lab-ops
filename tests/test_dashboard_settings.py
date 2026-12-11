"""The dashboards' settings (core.dashboard_settings, the Dashboard settings page): only the admin
role changes them, with a reason, inside the range, on the revision the form showed; a change is
audited once with changed values before and after; the database refuses a second row and a number
out of range; the page redraws a stale or refused form with what was typed; and the dashboard's
Waiting on the client row follows the number of days.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import ROLES
from core.dashboard_settings import ACTION, STALE, current, history, save_settings
from core.models import AuditEvent, DashboardSettings
from desk.story import happened_at
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db

OTHER_ROLES = [role for role in ROLES if role != "admin"]
FORM = {
    "waiting_on_client_days": "14",
    "complaint_days": "5",
    "reason": "Example chase after two weeks",
}
URL = "dashboard-settings"


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def admin(staff):
    return staff("settings-admin", "admin")


def save(actor, days=14, revision=0, reason="Example reason"):
    return save_settings(
        actor=actor, waiting_on_client_days=days, expected_revision=revision, reason=reason
    )


def stored():
    return DashboardSettings.objects.get()


def events():
    return AuditEvent.objects.filter(action=ACTION)


def laboratory_today():
    with timezone.override(timezone.get_default_timezone()):
        return timezone.localdate()


# ---------------------------------------------------------------------------- the service


def test_current_gives_the_starting_values_on_an_empty_table_and_writes_nothing():
    settings = current()
    assert settings.waiting_on_client_days == 7 and settings.revision == 0
    assert not DashboardSettings.objects.exists() and not events().exists()


@pytest.mark.parametrize("role", ROLES)
def test_only_the_admin_role_may_save(staff, role):
    actor = staff(f"who-{role}", role)
    if role == "admin":
        assert save(actor)[1] is True
        return
    with pytest.raises(PermissionDenied):
        save(actor)
    assert not DashboardSettings.objects.exists() and not events().exists()


def test_a_superuser_without_the_admin_role_may_not_save():
    owner = User.objects.create_superuser("settings-owner", "owner@example.invalid", PASSWORD)
    with pytest.raises(PermissionDenied):  # superuser status alone grants no application role
        save(owner)
    assert not DashboardSettings.objects.exists()


def test_a_portal_account_may_not_save(client_org, portal_user):
    with pytest.raises(PermissionDenied):
        save(portal_user(client_org))
    assert not DashboardSettings.objects.exists()


def test_a_deactivated_admin_may_not_save(admin):
    User.objects.filter(pk=admin.pk).update(is_active=False)
    admin.refresh_from_db()
    with pytest.raises(PermissionDenied):
        save(admin)
    assert not DashboardSettings.objects.exists() and not events().exists()


@pytest.mark.parametrize("reason", ["", "   ", "\n\t "])
def test_a_reason_is_required(admin, reason):
    with pytest.raises(ValidationError) as caught:
        save(admin, reason=reason)
    assert "reason" in caught.value.message_dict
    assert not DashboardSettings.objects.exists() and not events().exists()


@pytest.mark.parametrize("days", [0, 91, -1, -30, True, False, "7", "14", 7.0, None])
def test_days_must_be_a_whole_number_from_1_to_90(admin, days):
    with pytest.raises(ValidationError) as caught:
        save(admin, days=days)
    assert "waiting_on_client_days" in caught.value.message_dict
    assert not DashboardSettings.objects.exists() and not events().exists()


def test_the_limits_themselves_are_accepted(admin):
    assert save(admin, days=1)[0].waiting_on_client_days == 1
    assert save(admin, days=90, revision=1)[0].waiting_on_client_days == 90
    assert stored().revision == 2 and events().count() == 2


def test_a_stale_revision_is_refused_and_changes_nothing(admin, staff):
    other = staff("settings-other", "admin")
    save(other, days=10)  # revision 1
    with pytest.raises(ValidationError) as caught:
        save(admin, days=30, revision=0)
    assert caught.value.messages == [STALE]
    assert stored().waiting_on_client_days == 10 and stored().revision == 1
    assert events().count() == 1


def test_a_revision_ahead_of_the_settings_is_refused_too(admin):
    with pytest.raises(ValidationError) as caught:
        save(admin, revision=5)
    assert caught.value.messages == [STALE]
    assert not DashboardSettings.objects.exists()


def test_no_revision_is_refused(admin):
    with pytest.raises(ValidationError) as caught:
        save(admin, revision=None)
    assert caught.value.messages == [STALE]
    assert not DashboardSettings.objects.exists() and not events().exists()


def test_a_save_that_changes_nothing_records_nothing_and_keeps_the_revision(admin):
    unsaved, changed = save(admin, days=7, revision=0)  # the starting value
    assert changed is False and unsaved.revision == 0
    assert not DashboardSettings.objects.exists() and not events().exists()
    save(admin, days=21, revision=0)
    again, changed = save(admin, days=21, revision=1, reason="Example: the same number")
    assert changed is False and again.revision == 1
    assert stored().revision == 1 and events().count() == 1


def test_a_change_advances_the_revision_by_one_and_is_audited_once(admin):
    settings, changed = save(admin, days=14, revision=0, reason="  Example chase after 14  ")
    assert changed is True and settings.pk == 1 and settings.revision == 1
    row = stored()
    assert row.pk == 1 and row.waiting_on_client_days == 14 and row.revision == 1
    [event] = events()
    assert event.actor == admin and event.reason == "Example chase after 14"
    assert event.before == {"waiting_on_client_days": 7}
    assert event.after == {"waiting_on_client_days": 14}
    assert event.object_id == "1"
    second, _ = save(admin, days=30, revision=1)
    assert second.revision == 2 and DashboardSettings.objects.count() == 1
    newest = events().order_by("-occurred_at").first()
    assert newest.before == {"waiting_on_client_days": 14}
    assert newest.after == {"waiting_on_client_days": 30}


def test_the_database_refuses_a_second_row():
    DashboardSettings.objects.create(pk=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        DashboardSettings.objects.create(pk=2)


def test_the_database_refuses_a_row_that_is_not_number_one():
    with pytest.raises(IntegrityError), transaction.atomic():
        DashboardSettings.objects.create(pk=2)


@pytest.mark.parametrize("days", [0, 91])
def test_the_database_refuses_days_out_of_range(days):
    with pytest.raises(IntegrityError), transaction.atomic():
        DashboardSettings.objects.create(pk=1, waiting_on_client_days=days)
    DashboardSettings.objects.create(pk=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        DashboardSettings.objects.filter(pk=1).update(waiting_on_client_days=days)
    assert stored().waiting_on_client_days == 7


def test_history_lists_the_newest_change_first(admin):
    save(admin, days=10, revision=0, reason="Example first")
    save(admin, days=20, revision=1, reason="Example second")
    assert [event.reason for event in history()] == ["Example second", "Example first"]


# ---------------------------------------------------------------------------- the page


def test_the_admin_sees_the_form_with_the_current_value_and_revision(client, admin):
    save(admin, days=21, revision=0)
    client.force_login(admin)
    response = client.get(reverse(URL))
    assert response.status_code == 200
    form = response.context["form"]
    assert form["waiting_on_client_days"].value() == 21
    assert form["expected_revision"].value() == 1
    assert 'name="expected_revision" value="1"' in response.content.decode()
    assert "no-store" in response["Cache-Control"]


def test_the_form_starts_at_the_starting_values(client, admin):
    client.force_login(admin)
    form = client.get(reverse(URL)).context["form"]
    assert form["waiting_on_client_days"].value() == 7 and form["expected_revision"].value() == 0


@pytest.mark.parametrize("role", OTHER_ROLES)
def test_every_other_staff_role_is_refused(client, staff, role):
    client.force_login(staff(f"page-{role}", role))
    assert client.get(reverse(URL)).status_code == 403
    assert client.post(reverse(URL), FORM | {"expected_revision": "0"}).status_code == 403
    assert not DashboardSettings.objects.exists()


def test_a_portal_account_is_refused(client, client_org, portal_user):
    client.force_login(portal_user(client_org))
    assert client.get(reverse(URL)).status_code == 403
    assert client.post(reverse(URL), FORM | {"expected_revision": "0"}).status_code == 403
    assert not DashboardSettings.objects.exists()


def test_a_superuser_without_the_admin_role_is_refused(client):
    owner = User.objects.create_superuser("page-owner", "owner@example.invalid", PASSWORD)
    client.force_login(owner)
    assert client.get(reverse(URL)).status_code == 403


def test_anonymous_visitors_are_sent_to_sign_in(client, db):
    response = client.get(reverse(URL))
    assert response.status_code == 302 and reverse("account_login") in response.url
    assert client.post(reverse(URL), FORM).status_code == 302
    assert not DashboardSettings.objects.exists()


def test_a_valid_post_saves_and_returns_to_the_dashboard(client, admin):
    client.force_login(admin)
    response = client.post(reverse(URL), FORM | {"expected_revision": "0"})
    assert response.status_code == 302 and response.url == reverse("dashboard")
    assert stored().waiting_on_client_days == 14 and stored().revision == 1
    [event] = events()
    assert event.actor == admin and event.reason == FORM["reason"]


def test_a_post_that_changes_nothing_still_returns_to_the_dashboard(client, admin):
    client.force_login(admin)
    response = client.post(
        reverse(URL), FORM | {"waiting_on_client_days": "7", "expected_revision": "0"}
    )
    assert response.status_code == 302 and response.url == reverse("dashboard")
    assert not events().exists()


def test_a_stale_form_is_drawn_again_with_what_was_typed_and_the_current_revision(
    client, admin, staff
):
    client.force_login(admin)
    opened = client.get(reverse(URL)).context["form"]["expected_revision"].value()
    assert opened == 0
    save(staff("page-other", "admin"), days=10, revision=0, reason="Example colleague")
    typed = {
        "waiting_on_client_days": "30",
        "complaint_days": "10",
        "reason": "Example my own reason",
    }
    response = client.post(reverse(URL), typed | {"expected_revision": str(opened)})
    assert response.status_code == 200
    form = response.context["form"]
    assert STALE in form.non_field_errors()
    assert STALE in response.content.decode().replace("&#x27;", "'")
    assert form["waiting_on_client_days"].value() == "30"
    assert form["complaint_days"].value() == "10"
    assert form["reason"].value() == "Example my own reason"
    assert form["expected_revision"].value() == "1"  # the revision as it stands now
    assert 'name="expected_revision" value="1"' in response.content.decode()
    assert stored().waiting_on_client_days == 10 and events().count() == 1
    assert "no-store" in response["Cache-Control"]
    # Sent again as drawn, it succeeds.
    again = client.post(
        reverse(URL), typed | {"expected_revision": form["expected_revision"].value()}
    )
    assert again.status_code == 302
    assert stored().waiting_on_client_days == 30 and stored().revision == 2
    assert stored().complaint_days == 10
    assert events().count() == 2


def test_a_missing_reason_is_refused_with_a_field_error_and_the_input_kept(client, admin):
    client.force_login(admin)
    response = client.post(
        reverse(URL),
        {
            "waiting_on_client_days": "14",
            "complaint_days": "5",
            "reason": "",
            "expected_revision": "0",
        },
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert "reason" in form.errors and form["waiting_on_client_days"].value() == "14"
    assert not DashboardSettings.objects.exists() and not events().exists()
    blank = client.post(reverse(URL), FORM | {"reason": "   ", "expected_revision": "0"})
    assert "reason" in blank.context["form"].errors
    assert not DashboardSettings.objects.exists()


@pytest.mark.parametrize("days", ["0", "91", "-3", "abc", "", "7.5"])
def test_a_number_out_of_range_or_not_whole_is_refused_with_a_field_error(client, admin, days):
    client.force_login(admin)
    response = client.post(
        reverse(URL), FORM | {"waiting_on_client_days": days, "expected_revision": "0"}
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert "waiting_on_client_days" in form.errors
    assert form["waiting_on_client_days"].value() == days
    assert form["reason"].value() == FORM["reason"]
    assert not DashboardSettings.objects.exists() and not events().exists()


def test_the_history_shows_who_the_days_before_and_after_and_the_reason_newest_first(
    client, admin, staff
):
    colleague = staff("settings-colleague", "admin")
    colleague.first_name, colleague.last_name = "Casey", "Example"
    colleague.save()
    save(admin, days=10, revision=0, reason="Example reason one")
    save(colleague, days=20, revision=1, reason="Example reason two")
    save(admin, days=30, revision=2, reason="Example reason three")
    client.force_login(admin)
    response = client.get(reverse(URL))
    assert [event.reason for event in response.context["history"]] == [
        "Example reason three",
        "Example reason two",
        "Example reason one",
    ]
    html = response.content.decode()
    assert html.index("Example reason three") < html.index("Example reason two")
    assert html.index("Example reason two") < html.index("Example reason one")
    assert "30 days (was 20 days)" in html and "20 days (was 10 days)" in html
    assert "10 days (was 7 days)" in html
    assert "Casey Example" in html and admin.username in html


@pytest.mark.confirmation
def test_the_page_does_not_ask_for_the_password_again(client, admin):
    # Confirm it is you covers account, role, security and session-limit changes, not these
    # settings (accounts.confirmation): no password field, and a save needs no confirmation.
    client.force_login(admin)
    page = client.get(reverse(URL))
    assert "password" not in page.context["form"].fields
    assert b'name="password"' not in page.content
    response = client.post(reverse(URL), FORM | {"expected_revision": "0"})
    assert response.status_code == 302
    assert stored().waiting_on_client_days == 14


# ---------------------------------------------------------------------------- the dashboard


def row_of(response, key="waiting-on-client"):
    return next(item for item in response.context["queues"] if item.row.key == key)


def test_the_settings_link_shows_only_to_the_admin_role(client, staff):
    link = f'href="{reverse(URL)}"'.encode()
    for role in ROLES:
        client.force_login(staff(f"link-{role}", role))
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        assert (link in response.content) == (role == "admin"), role
        assert response.context["can_change_settings"] == (role == "admin")


def test_the_waiting_row_follows_the_number_of_days(client, admin):
    client.force_login(admin)
    first = row_of(client.get(reverse("dashboard"), {"dashboard": "my-work"}))
    assert parse_qs(urlsplit(first.url).query)["waiting_before"] == [
        (laboratory_today() - timedelta(days=7)).isoformat()
    ]
    assert first.note == "More than 7 days" and "7 days" in first.definition
    save(admin, days=21)
    response = client.get(reverse("dashboard"), {"dashboard": "my-work"})
    waiting = row_of(response)
    assert parse_qs(urlsplit(waiting.url).query)["waiting_before"] == [
        (laboratory_today() - timedelta(days=21)).isoformat()
    ]
    assert waiting.note == "More than 21 days"
    assert "more than 21 days" in waiting.definition
    html = response.content.decode()
    assert "More than 21 days" in html and "more than 21 days" in html
    save(admin, days=1, revision=1)
    one = row_of(client.get(reverse("dashboard"), {"dashboard": "my-work"}))
    assert one.note == "More than 1 day" and "more than 1 day," in one.definition


def test_the_history_gives_the_laboratory_s_time_whatever_zone_is_active(client, admin, settings):
    """The form is drawn in the laboratory's time zone, as the Dashboard is (review round 1, the
    case beside its dateline finding)."""
    settings.TIME_ZONE = "America/New_York"
    with happened_at(datetime(2026, 12, 8, 4, 59, tzinfo=UTC)):  # 23:59 on the 7th in New York
        save(admin, days=10, revision=0)
    client.force_login(admin)
    with timezone.override("Asia/Tokyo"):
        page = client.get(reverse(URL)).content.decode()
    assert "2026-12-07 23:59" in page and "2026-12-08 13:59" not in page


def test_the_history_s_caption_counts_every_change_and_lists_the_newest_twenty(client, admin):
    for revision in range(22):
        save(admin, days=revision + 1, revision=revision, reason=f"Example change {revision + 1}")
    client.force_login(admin)
    response = client.get(reverse(URL))
    assert response.context["changes"] == 22 and len(response.context["history"]) == 20
    page = response.content.decode()
    assert "Changes to the settings (22)" in page
    assert "The 20 newest of 22 changes are listed." in page
    assert "Example change 22" in page and "Example change 3<" in page
    assert "Example change 2<" not in page and "Example change 1<" not in page


@pytest.mark.parametrize("bad", [True, None, 0, 61, "5"])
def test_complaint_days_validated_in_service(admin, bad):
    with pytest.raises(ValidationError) as error:
        save_settings(
            actor=admin,
            waiting_on_client_days=10,
            complaint_days=bad,
            expected_revision=0,
            reason="Example",
        )
    assert "complaint_days" in error.value.message_dict
    assert not DashboardSettings.objects.exists() and not events().exists()


@pytest.mark.parametrize("bad", [0, 61])
def test_database_blocks_invalid_complaint_days(bad):
    with pytest.raises(IntegrityError), transaction.atomic():
        DashboardSettings.objects.create(pk=1, complaint_days=bad)


def test_complaint_days_start_at_five_and_share_one_revision_and_audit_event(client, admin):
    client.force_login(admin)
    assert client.get(reverse(URL)).context["form"]["complaint_days"].value() == 5
    data = FORM | {"expected_revision": "0", "complaint_days": "1"}
    assert client.post(reverse(URL), data).status_code == 302
    event = events().get()
    assert event.before == {"waiting_on_client_days": 7, "complaint_days": 5}
    assert event.after == {"waiting_on_client_days": 14, "complaint_days": 1}
    data.update(expected_revision="1", complaint_days="60")
    assert client.post(reverse(URL), data).status_code == 302
    event = events().exclude(pk=event.pk).get()
    assert event.before == {"complaint_days": 1}
    assert event.after == {"complaint_days": 60}
    assert stored().revision == 2 and stored().complaint_days == 60
    assert "Complaint without a decision after 60 days (was 1 day)" in client.get(reverse(URL)).text


@pytest.mark.parametrize("bad", ["0", "61", "3.2", ""])
def test_complaint_days_refused_and_input_kept(client, admin, bad):
    client.force_login(admin)
    data = FORM | {"expected_revision": "0", "complaint_days": bad}
    response = client.post(reverse(URL), data)
    assert response.status_code == 200
    form = response.context["form"]
    assert "complaint_days" in form.errors
    assert form["complaint_days"].value() == bad
    assert not DashboardSettings.objects.exists()
