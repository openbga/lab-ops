"""Administrator placement setup, read-only trials and session-bound CSV previews."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from desk.models import ServiceRequest
from locations.models import Region, RegionCountry
from request_forms.models import FieldKind, RequestTemplate, TemplateField
from routing import placement_import, services
from routing.models import Rule, RuleRun
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db


def url(action, rule=None):
    return reverse(f"routing:placement-{action}", args=[rule.pk] if rule else [])


@pytest.fixture
def editor(client, staff):
    admin = staff("placements", "admin")
    client.force_login(admin)
    return admin


@pytest.fixture
def draft():
    north = Region.objects.create(name="North")
    RegionCountry.objects.create(country="CA", region=north)
    team = Team.objects.create(name="Northern intake", slug="north")
    return {
        "name": "North intake",
        "team": str(team.pk),
        "place": f"region:{north.pk}",
        "reason": "Handle regional inquiries.",
    }


@pytest.fixture
def field():
    group = RequestCategory.objects.create(name="Products", key="products")
    category = RequestCategory.objects.create(name="Returns", key="returns", parent=group)
    template = RequestTemplate.objects.create(name="Return goods", key="goods", category=category)
    return TemplateField.objects.create(
        label="Product line",
        key="line",
        template=template,
        kind=FieldKind.CHOICE,
        choices=["Special: A", "Regular"],
    )


def test_setup_requires_locations_and_admin(client, editor, staff):
    rule = services.create_rule(
        actor=editor, name="General", priority="high", conditions={"all": []}, reason="Triage"
    )
    paths = [url(action) for action in ("list", "create", "import", "try")]
    paths.extend(url(action, rule) for action in ("change", "retire"))
    for path in paths:
        assert client.get(path).status_code == 403
    Region.objects.create(name="North")
    for action in ("change", "retire"):
        assert client.get(url(action, rule)).status_code == 404
    client.force_login(staff("viewer", "supervisor"))
    for path in paths:
        assert client.get(path).status_code == 403
        assert client.post(path, {}).status_code == (405 if path == url("list") else 403)


def test_order_and_filtered_warnings_keep_history(client, editor, draft, field):
    assert b"No placement rules yet" in client.get(url("list")).content
    assert client.post(url("create"), draft).url == url("list")
    regional = Rule.objects.get(placement=True)
    assert client.post(url("create"), dict(draft, place="country:CA", name="Canada")).url == url(
        "list"
    )
    page = client.get(url("list"))
    assert [r.current.name for r in page.context["rules"]] == ["Canada", "North intake"]
    assert b"Earlier rules cover every matching ticket" in page.content
    page = client.get(url("list"), {"status": "review", "q": "North intake"})
    assert list(page.context["rules"]) == [regional]
    assert b"Earlier rules cover every matching ticket" in page.content
    assert not client.get(url("list"), {"status": "bad"}).context["rules"]
    assert client.get(url("list"), {"per_page": 3}).status_code == 400
    duplicate = client.post(url("create"), draft)
    assert b"already tests exactly" in duplicate.content
    assert duplicate.context["form"]["place"].value() == draft["place"]
    change = url("change", regional)
    assert client.get(change).context["form"]["place"].value() == draft["place"]
    post = dict(
        draft,
        expected_revision=1,
        name="New name",
        scope=f"group:{field.template.category.parent_id}",
    )
    assert client.post(change, post).url == url("list")
    stale = client.post(change, dict(post, name="Unsaved"))
    assert services.STALE.encode() in stale.content
    assert stale.context["form"]["name"].value() == "Unsaved"
    retire = url("retire", regional)
    assert services.STALE.encode() in client.post(retire, post).content
    assert client.post(retire, dict(post, expected_revision=2)).url == url("list")
    assert client.get(change).status_code == 404
    assert client.get(retire).status_code == 404
    retired = client.get(url("list"), {"status": "retired"})
    assert list(retired.context["rules"]) == [regional]
    assert change.encode() not in retired.content
    detail = reverse("routing:rule-detail", args=[regional.pk])
    assert detail.encode() in retired.content
    assert b"North intake" in client.get(detail).content


def test_trial_shows_destination_and_source_without_a_ticket(client, editor, draft, field):
    category = field.template.category
    answer = f"answer.{field.pk}:Special: A"
    assert (
        client.post(
            url("create"), dict(draft, answer=answer, scope=f"category:{category.pk}")
        ).status_code
        == 302
    )
    sample = {"category": str(category.pk), "country": "CA"}
    page = client.post(url("try"), {**sample, "answer": answer})
    assert page.context["source"] == Rule.objects.get().current
    assert page.context["region"] == "North"
    assert b"Northern intake" in page.content and b"Main laboratory" in page.content
    assert b"Stops the list" in page.content
    category.default_team_id = draft["team"]
    category.save()
    assert b"Category team" in client.post(url("try"), sample).content
    services.create_rule(
        actor=editor,
        name="Second desk",
        team=category.default_team,
        conditions={"all": []},
        reason="Triage",
    )
    assert client.post(url("try"), sample).context["source"].name == "Second desk"
    assert not ServiceRequest.objects.exists()
    assert not RuleRun.objects.exists()


def upload(client, data):
    return client.post(url("import"), {"file": SimpleUploadedFile("new.csv", data)})


def test_preview_requires_same_session_and_unchanged_rules(client, editor, draft):
    assert b"Line 2" in upload(client, b"name,team\nNew,bogus\n").content
    data = b"name,team,country\nWest,north,US\n"
    preview = upload(client, data)
    assert b"Northern intake" in preview.content
    token = preview.context["form"]["token"].value()
    post = {"token": token, "step": "confirm"}
    another = Client()
    another.force_login(editor)
    assert b"no longer available" in another.post(url("import"), post).content
    assert "reason" in client.post(url("import"), post).context["form"].errors
    assert not Rule.objects.exists()
    post["reason"] = "Add West"
    client.post(url("create"), draft)
    stale = client.post(url("import"), post)
    assert placement_import.STALE.encode() in stale.content
    assert stale.context["form"]["reason"].value() == "Add West"
    post["token"] = upload(client, data).context["form"]["token"].value()
    assert client.post(url("import"), post).url == url("list")
    assert b"no longer available" in client.post(url("import"), post).content
    assert Rule.objects.filter(placement=True).count() == 2


def test_unavailable_answer_hidden_on_edit_trial_history_and_preview(client, editor, draft, field):
    answer = f"answer.{field.pk}:Special: A"
    client.post(url("create"), dict(draft, answer=answer))
    rule = Rule.objects.get()
    detail = reverse("routing:rule-detail", args=[rule.pk])
    change = url("change", rule)
    assert client.get(change).context["form"]["answer"].value() == answer
    preview = upload(client, b"name,team,field,answer\nWest,north,goods.line,Special: A\n")
    token = preview.context["form"]["token"].value()
    field.holds_patient_information = True
    field.save()
    for path in (change, detail, url("list"), url("try"), url("import")):
        page = client.get(path)
        assert b"Special: A" not in page.content and b"Product line" not in page.content
    assert b"Unavailable condition" in client.get(change).content
    for path in (change, url("try")):
        page = client.post(path, dict(draft, expected_revision=1, answer=answer))
        assert b"Special: A" not in page.content
        assert "answer" in page.context["form"].errors
        assert page.context["form"]["answer"].value() == "unavailable"
    post = dict(draft, expected_revision=1, name="Correction", answer="unavailable")
    assert "answer" in client.post(change, post).context["form"].errors
    blocked = client.post(url("import"), {"step": "confirm", "token": token})
    assert b"Special: A" not in blocked.content and b"Import blocked" in blocked.content
    assert rule.revisions.count() == 1
