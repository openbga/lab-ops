"""Browser-facing inventory rules, including the counts above the register."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import User
from core.models import LabModule
from inventory import services
from inventory.models import Item, Lot, Movement
from locations.models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory

pytestmark = pytest.mark.django_db


def user(name, role):
    actor = User.objects.create_user(name, f"{name}@example.invalid")
    actor.groups.add(Group.objects.get_or_create(name=role)[0])
    return actor


@pytest.fixture
def manager(client):
    LabModule.objects.create(key="inventory", is_enabled=True, revision=1)
    actor = user("stock-manager", "supervisor")
    client.force_login(actor)
    return actor


@pytest.fixture
def lab(db):
    return PerformingLaboratory.objects.get_or_create(pk=INITIAL_LABORATORY_ID, defaults=STARTER)[0]


@pytest.fixture
def item(manager, lab):
    return services.create_item(
        actor=manager, laboratory=lab, code="BAG", name="Small bags", unit="boxes", minimum=4
    )


def url(route, obj=None):
    return reverse(f"inventory:{route}", args=[obj.pk] if obj else [])


def test_stock_journey_and_stale_forms(client, manager, lab):
    assert "No items yet" in client.get(url("list")).text
    fields = {"code": "ROLL", "name": "Labels", "unit": "m", "laboratory": lab.pk}
    response = client.post(url("create"), fields)
    item = Item.objects.get()
    assert response.url == url("item", item)
    assert "No lots received" in client.get(response.url).text
    assert "code" in client.post(url("create"), fields).context["form"].errors
    delivery = {"number": "R01", "location": "Front", "quantity": "4.125"}
    response = client.post(url("receive-lot", item), delivery)
    lot = Lot.objects.get()
    assert response.url == url("lot", lot)
    assert "4.125 m" in client.get(response.url).text
    assert "number" in client.post(url("receive-lot", item), delivery).context["form"].errors
    for action, revision, quantity in [("receive", 1, "1.25"), ("issue", 2, "2")]:
        assert (
            client.post(url(action, lot), {"revision": revision, "quantity": quantity}).url
            == response.url
        )
    correction = {"revision": 2, "quantity": "3", "reason": "Physical count"}
    refused = client.post(url("recount", lot), correction)
    assert "This lot changed" in refused.text
    assert refused.context["form"]["reason"].value() == correction["reason"]
    correction["revision"] = 3
    assert (
        "reason"
        in client.post(url("recount", lot), {**correction, "reason": " "}).context["form"].errors
    )
    assert client.post(url("recount", lot), correction).url == response.url
    assert Movement.objects.count() == 4
    history = client.get(response.url).text
    assert "Change -0.375 · Balance 3 m" in history and "Physical count" in history


def test_register_counts_search_without_losing_lots(client, manager, item):
    day = services.today()
    for key, quantity, expires in [("old", 50, -1), ("one", 1, 30), ("two", 3, 31)]:
        services.receive_lot(
            actor=manager,
            item_id=item.pk,
            number=key,
            location="Shelf",
            quantity=quantity,
            expires_on=day + timedelta(days=expires),
        )
    services.create_item(
        actor=manager, laboratory=item.laboratory, code="P", name="Pens", unit="pack"
    )
    register = client.get(url("list"))
    assert [tab["label"] for tab in register.context["tabs"]] == [
        "All items (2)",
        "Low stock (1)",
        "Out of stock (1)",
        "Expires within 30 days (1)",
        "Expired stock (1)",
    ]
    for key in ["low", "expiring", "expired"]:
        page = client.get(url("list"), {"q": "old", "show": key, "laboratory": item.laboratory_id})
        (row,) = page.context["page_obj"]
        assert row.pk == item.pk and row.available == Decimal(4)
        assert "All items (1)" == page.context["tabs"][0]["label"]
    assert not client.get(url("list"), {"show": "invalid"}).context["page_obj"]
    assert "Available stock excludes expired lots." in client.get(url("item", item)).text


def test_read_only_forms_and_module_off(client, manager, item):
    lot = services.receive_lot(
        actor=manager, item_id=item.pk, number="S", location="Shelf", quantity=2
    )
    client.force_login(user("stock-reader", "technical"))
    pages = [url("list"), url("item", item), url("lot", lot)]
    forms = [
        url("create"),
        url("edit-item", item),
        url("edit-lot", lot),
        url("receive-lot", item),
        *(url(action, lot) for action in ("issue", "receive", "recount")),
    ]
    for path in pages:
        response = client.get(path)
        assert response.status_code == 200
        assert not any(f'href="{form}"' in response.text for form in forms)
    for path in forms:
        assert client.get(path).status_code == 403
        assert client.post(path, {"quantity": 1, "revision": 1}).status_code == 403
    assert Movement.objects.count() == 1
    client.force_login(manager)
    for path in pages + forms:
        response = client.get(path)
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"].startswith("inventory-")
    LabModule.objects.filter(key="inventory").update(is_enabled=False)
    for path in pages + forms:
        assert client.get(path).status_code == 404
        assert client.post(path).status_code == 404


def test_query_budget(client, manager, item, django_assert_max_num_queries):
    client.get(url("list"))
    with django_assert_max_num_queries(40):
        assert len(client.get(url("list")).context["page_obj"]) == 1
    for n in range(28):
        services.create_item(
            actor=manager, laboratory=item.laboratory, code=f"TEST-{n}", name="Test", unit="m"
        )
    with django_assert_max_num_queries(40):
        page = client.get(url("list"), {"sort": "-available"})
    assert len(page.context["page_obj"]) == 25


def test_history_and_lots_page_independently(client, manager, item, django_assert_max_num_queries):
    for n in range(26):
        lot = services.receive_lot(
            actor=manager, item_id=item.pk, number=f"L{n:02}", location="A", quantity=1
        )
        item = services.edit_item(
            actor=manager,
            item_id=item.pk,
            revision=item.revision,
            name=item.name,
            minimum=n,
            reason=f"Threshold review {n:02}",
        )
    client.get(url("item", item))
    with django_assert_max_num_queries(40):
        first = client.get(url("item", item))
    assert len(first.context["lots"]) == len(first.context["history"]) == 25
    assert "?history=2#inventory-history-heading" in first.text
    assert first.text.index("Threshold review 01") < first.text.index("Threshold review 25")
    earlier = client.get(url("item", item), {"history": 2})
    assert "Threshold review 00" in earlier.text and "Threshold review 01" not in earlier.text
    assert "history=2&amp;page=2#inventory-lots-heading" in earlier.text
    last = client.get(url("item", item), {"history": 2, "page": 2})
    assert list(last.context["lots"]) == [lot] and "Threshold review 00" in last.text
    for _ in range(25):
        lot = services.receive_stock(
            actor=manager, lot_id=lot.pk, revision=lot.revision, quantity=1
        )
    with django_assert_max_num_queries(40):
        latest = client.get(url("lot", lot))
    assert "page=2#inventory-history-heading" in latest.text
    assert latest.text.index("Balance 2 boxes") < latest.text.index("Balance 26 boxes")
    earlier = client.get(url("lot", lot), {"page": 2})
    assert "Balance 1 boxes" in earlier.text and "Balance 2 boxes" not in earlier.text


def test_history_displays_the_entered_unit_and_reason_as_text(client, manager, lab):
    item = services.create_item(
        actor=manager, laboratory=lab, code="KIT", name="Kit", unit="pairs & <tags>"
    )
    lot = services.receive_lot(
        actor=manager, item_id=item.pk, number="B", location="Shelf", quantity=3
    )
    services.issue_stock(
        actor=manager,
        lot_id=lot.pk,
        revision=lot.revision,
        quantity=1,
        reason="For <receiving> & returns",
    )
    history = client.get(url("lot", lot)).text
    assert "Balance 2 pairs &amp; &lt;tags&gt;" in history
    assert "For &lt;receiving&gt; &amp; returns" in history
    assert "<tags>" not in history and "<receiving>" not in history


def test_status_sort_uses_displayed_availability_even_without_a_minimum(client, manager, item, lab):
    stocked = services.create_item(actor=manager, laboratory=lab, code="A", name="Tape", unit="m")
    empty = services.create_item(
        actor=manager, laboratory=lab, code="Z", name="Labels", unit="rolls"
    )
    for supply in [stocked, item]:
        services.receive_lot(
            actor=manager, item_id=supply.pk, number="ONE", location="Store", quantity=1
        )
    for sort, expected in (
        ("status", [stocked, item, empty]),
        ("-status", [empty, item, stocked]),
    ):
        assert list(client.get(url("list"), {"sort": sort}).context["page_obj"]) == expected


def test_translated_panels_and_expiry_agree_at_midnight(client, manager, item, monkeypatch):
    day = services.today()
    lot = services.receive_lot(
        actor=manager, item_id=item.pk, number="LAST", location="Shelf", quantity=4, expires_on=day
    )
    client.post(reverse("account-language"), {"language": "ar"})
    days = iter([day, day + timedelta(days=1)])
    monkeypatch.setattr(services, "today", lambda: next(days))
    page = client.get(url("item", item))
    assert page.context["today"] == day and page.context["item"].available == 4
    assert 'dir="rtl"' in page.text
    assert 'id="inventory-stock-heading"' in page.text
    assert 'id="inventory-lots-heading"' in page.text
    assert next(days) > day
    monkeypatch.setattr(services, "today", lambda: day)
    detail = client.get(url("lot", lot))
    assert 'id="inventory-lot-heading"' in detail.text
    assert 'id="inventory-history-heading"' in detail.text


def test_edit_forms_retain_prior_facts_and_block_stale_issues(client, manager, item):
    lot = services.receive_lot(
        actor=manager, item_id=item.pk, number="Q", location="Shelf", quantity=6
    )
    opening = client.get(url("issue", lot)).context["form"]
    fields = {
        "name": "Small paper bags",
        "minimum": "6",
        "revision": 1,
        "reason": "Update minimum.",
    }
    assert client.post(url("edit-item", item), fields).url == url("item", item)
    saved = client.get(url("item", item))
    assert saved.context["item"].low
    assert "Small paper bags" in saved.text and "Small bags" in saved.text
    assert "Update minimum." in saved.text
    assert "This item changed" in client.post(url("edit-item", item), fields).text
    location = {"location": "Cupboard", "revision": 1, "reason": "Moved during count."}
    assert client.post(url("edit-lot", lot), location).url == url("lot", lot)
    saved = client.get(url("lot", lot))
    assert (
        "Cupboard" in saved.text and "Shelf" in saved.text and "Moved during count." in saved.text
    )
    assert saved.context["lot"].balance == 6
    stale = client.post(url("issue", lot), {"quantity": 1, "revision": opening["revision"].value()})
    assert "This lot changed" in stale.text and lot.movements.count() == 2
