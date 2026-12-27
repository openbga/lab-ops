"""Role defaults, the administrator editor and its audited, revision-checked save."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection
from django.urls import reverse

from accounts.roles import ROLE_LABELS, ROLES, expand_roles
from core import menu_defaults
from core.menu_defaults import DEFAULTS, for_roles
from core.menu_defaults_forms import MenuDefaultsForm
from core.models import AuditEvent, Lab
from core.templatetags.navigation import STAFF_MENU_ROLES


@pytest.fixture
def lab(db):
    return Lab.objects.create(name="Example Laboratory")


@pytest.fixture
def admin(staff):
    return staff("menu-manager", "admin")


def save(actor, revision=1, reason="Update the shift menu", **changes):
    return menu_defaults.save_settings(
        actor=actor, choices=DEFAULTS | changes, expected_revision=revision, reason=reason
    )


def events():
    return AuditEvent.objects.filter(action=menu_defaults.ACTION)


def test_defaults_combine_in_role_order_except_for_administrators():
    assert for_roles(["admin"], None) == ["dashboard", "requests", "clients"]
    assert for_roles(["supervisor"], {}) == ["dashboard", "requests", "desk-reports"]
    assert for_roles(["client_services"], {}) == ["dashboard", "requests", "clients"]
    assert for_roles(["account_manager"], {}) == ["dashboard", "clients", "due"]
    assert for_roles(["technical"], {}) == ["dashboard", "requests", "my-tasks"]
    assert for_roles(["technical", "account_manager"], {}) == [
        "dashboard",
        "clients",
        "due",
        "requests",
        "my-tasks",
    ]
    assert for_roles(expand_roles(["admin"]), {"admin": ["clients"]}) == ["clients"]
    assert for_roles(ROLES, {"admin": []}) == []
    assert for_roles(["technical"], {"technical": []}) == []
    assert for_roles(["other"], {}) == []
    assert for_roles(["technical"], {"technical": ["old-page", "menu-defaults", "due"]}) == ["due"]


def test_editor_uses_only_static_destinations_for_each_role():
    form = MenuDefaultsForm(initial=DEFAULTS)
    for role in ROLES:
        field = form.fields[role]
        keys = list(dict(field.choices))
        assert field.label == ROLE_LABELS[role]
        assert not field.required and field.widget.allow_multiple_selected
        assert keys[:3] == DEFAULTS[role]
        assert "accounts-roles" not in keys
        assert set(keys) == {
            key
            for key, roles in STAFF_MENU_ROLES.items()
            if expand_roles([role]).intersection(roles)
        }
    assert "import" in dict(form.fields["admin"].choices)
    assert "menu-defaults" in dict(form.fields["admin"].choices)


def test_read_and_write_require_the_admin_role(client, lab, staff, client_org, portal_user):
    url = reverse("menu-defaults")
    assert client.get(url).status_code == 302
    supervisor = staff("team-lead", "supervisor")
    owner = staff("owner", "unrelated")
    owner.is_superuser = owner.is_staff = True
    owner.save(update_fields=["is_staff", "is_superuser"])
    for user in (supervisor, owner, portal_user(client_org)):
        client.force_login(user)
        assert client.get(url).status_code == 403
        assert client.post(url, {"expected_revision": "1", "reason": "Clear"}).status_code == 403
        with pytest.raises(PermissionDenied):
            save(user, technical=[])
    assert not events().exists()


def test_writer_rechecks_admin_membership(lab, admin):
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        save(admin, technical=[])
    lab.refresh_from_db()
    assert lab.menu_revision == 1 and not events().exists()


def test_before_setup_does_not_create_a_laboratory(client, admin):
    client.force_login(admin)
    response = client.get(reverse("menu-defaults"))
    assert response.status_code == 200
    assert str(menu_defaults.NOT_READY) in response.content.decode()
    assert all(field.disabled for field in response.context["form"].fields.values())
    with pytest.raises(ValidationError, match="Set up the laboratory"):
        save(admin, technical=[])
    assert not Lab.objects.exists() and not events().exists()


def test_audit_covers_changed_roles_and_order_only(lab, admin):
    assert not save(admin)[1]
    assert not events().exists()
    ordered = ["clients", "requests", "dashboard"]
    stored, changed = save(admin, admin=ordered, technical=[], reason="  Prioritize clients  ")
    assert changed and stored.menu_revision == 2
    assert stored.menu_defaults == {"admin": ordered, "technical": []}
    assert not save(admin, revision=2, admin=ordered, technical=[])[1]
    lab.refresh_from_db()
    assert lab.menu_revision == 2 and lab.menu_defaults == stored.menu_defaults
    event = events().get()
    assert event.actor == admin and event.reason == "Prioritize clients"
    assert event.object_type == "core.lab" and event.object_id == str(lab.pk)
    assert event.before == {
        "menu_defaults": {"admin": DEFAULTS["admin"], "technical": DEFAULTS["technical"]},
        "menu_revision": 1,
    }
    assert event.after == {"menu_defaults": stored.menu_defaults, "menu_revision": 2}
    restored, changed = save(admin, revision=2)
    assert changed and restored.menu_revision == 3 and restored.menu_defaults == {}


def test_service_rejects_invalid_roles_destinations_reasons_and_revisions(lab, admin):
    for bad in (["accounts-roles"], ["unknown"], ["menu-defaults"], ["due", "due"], [[]], "due"):
        with pytest.raises(ValidationError) as error:
            save(admin, technical=bad)
        assert "technical" in error.value.message_dict
    with pytest.raises(ValidationError):
        save(admin, unsupported=["dashboard"])
    for reason in (None, "", "  ", "x" * 2001):
        with pytest.raises(ValidationError) as error:
            save(admin, technical=[], reason=reason)
        assert "reason" in error.value.message_dict
    for revision in (True, 1.0, None, 0, 2):
        with pytest.raises(ValidationError) as error:
            save(admin, revision=revision, technical=[])
        assert str(menu_defaults.STALE) in error.value.messages
    lab.refresh_from_db()
    assert lab.menu_revision == 1 and not events().exists()


def test_failed_audit_rolls_back_the_lab_change(lab, admin, monkeypatch):
    def unavailable(**event):
        raise IntegrityError("Synthetic audit failure")

    monkeypatch.setattr(menu_defaults, "record_event", unavailable)
    with pytest.raises(IntegrityError, match="Synthetic audit failure"):
        save(admin, technical=[])
    lab.refresh_from_db()
    assert lab.menu_revision == 1 and lab.menu_defaults == {} and not events().exists()


def test_editor_keeps_order_empty_roles_and_noop_saves(client, lab, admin):
    url = reverse("menu-defaults")
    client.force_login(admin)
    response = client.get(url)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert response.context["form"]["expected_revision"].value() == 1
    assert "Save defaults" in response.content.decode()
    ordered = ["my-tasks", "due", "dashboard"]
    data = DEFAULTS | {"admin": ordered, "technical": [], "reason": "Change shift priorities"}
    for revision in ("1", "2"):
        response = client.post(url, data | {"expected_revision": revision})
        assert response.status_code == 302 and response.url == reverse("dashboard")
        form = client.get(url).context["form"]
        assert form["expected_revision"].value() == 2
        assert form["admin"].value() == ordered and form["technical"].value() == []
        assert list(dict(form.fields["admin"].choices))[:3] == ordered
    assert events().count() == 1


def test_refused_form_keeps_input_and_shows_current_defaults_before_retry(client, lab, admin):
    client.force_login(admin)
    url = reverse("menu-defaults")
    save(admin, technical=["due"])
    selected = ["my-tasks", "clients"]
    data = DEFAULTS | {"technical": selected, "reason": "Prioritize open work"}
    for revision in ("1", "invalid"):
        response = client.post(url, data | {"expected_revision": revision})
        form = response.context["form"]
        assert response.status_code == 200 and form.non_field_errors()
        if revision == "1":
            assert str(menu_defaults.STALE) in form.non_field_errors()
        assert form["technical"].value() == selected
        assert list(dict(form.fields["technical"].choices))[:2] == selected
        assert form["reason"].value() == data["reason"]
        assert form["expected_revision"].value() == "2"
        assert ("Technical staff", "Due") in response.context["current"]
    for bad in (["ticket-rules"], ["clients", "clients"]):
        response = client.post(url, data | {"technical": bad, "expected_revision": "2"})
        assert "technical" in response.context["form"].errors
    assert events().count() == 1
    response = client.post(url, data | {"expected_revision": "2"})
    assert response.status_code == 302
    lab.refresh_from_db()
    assert lab.menu_revision == 3 and lab.menu_defaults == {"technical": selected}


@pytest.mark.django_db(transaction=True)
def test_two_edits_at_the_same_revision_commit_one_audited_change(lab, staff):
    people = [staff("early", "admin"), staff("late", "admin")]
    choices = [["clients"], ["my-tasks"]]
    start = Barrier(2)

    def submit(index):
        try:
            start.wait(timeout=15)
            try:
                return save(people[index], technical=choices[index])[1]
            except ValidationError as exc:
                assert str(menu_defaults.STALE) in exc.messages
                return False
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2), timeout=30))
    assert sum(results) == 1
    winner = results.index(True)
    lab.refresh_from_db()
    assert lab.menu_revision == 2 and lab.menu_defaults == {"technical": choices[winner]}
    assert events().get().actor == people[winner]
