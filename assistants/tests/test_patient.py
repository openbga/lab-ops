"""Synthetic one-value reads. No external application or live credentials."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.models import CapabilityEnd, User
from assistants.patient import read_value
from assistants.schema import Context, Unavailable
from clients.models import Client
from core.models import AuditEvent
from desk.emergency import patient_grant
from desk.models import EmergencyAccess, ServiceRequest
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from region_access.models import RegionPolicy
from request_forms.models import FieldValue, FilledForm, RequestTemplate, TemplateField
from taxonomy.models import RequestCategory
from teams.models import Team
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction

pytestmark = pytest.mark.django_db
ANSWER = "Synthetic answer 77"
PERSON_KEY = "SYNTHETIC-K77"
NUMBER = "REQ-000042"
FORM_EVENT = "request_form.value_revealed"
LINK_EVENT = "external_link.person_revealed"


def permission(code):
    return Permission.objects.get(content_type__app_label="accounts", codename=code)


@pytest.fixture
def case(settings):
    settings.PUBLIC_URL = "https://lab.example"
    staff = User.objects.create_user("holder", "holder@example.invalid")
    staff.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    grant = permission("view_patient_information")
    staff.user_permissions.add(grant)
    category = RequestCategory.objects.create(
        name="Collection",
        key="collection",
        parent=RequestCategory.objects.create(name="Service", key="service"),
    )
    ticket = ServiceRequest.objects.create(
        number=NUMBER,
        category=category,
        created_by=staff,
        subject="Synthetic",
        team=Team.objects.create(name="Office", slug="office"),
        channel="internal",
    )
    template = RequestTemplate.objects.create(category=category, name="Details", key="details")
    form = FilledForm.objects.create(
        request=ticket,
        template=template,
        created_by=staff,
        template_key=template.key,
        template_name=template.name,
        template_client_label=template.name,
    )

    def answer(key="reference", *, marked=True, captured=True, value=ANSWER):
        common = dict(key=key, label="Reference", audience="staff", position=1, kind="short_text")
        field = TemplateField.objects.create(
            template=template, holds_patient_information=marked, **common
        )
        return FieldValue.objects.create(
            filled_form=form,
            field=field,
            entered_by=staff,
            holds_patient_information=captured,
            value=value,
            **common,
        )

    def attach(*, person=True, removed=False):
        system, _ = ExternalSystem.objects.get_or_create(key="registry", name="Registry")
        link = ExternalRecordLink.objects.create(
            system=system,
            record_type="participant" if person else "order",
            display_label="Masked",
            identifier=PERSON_KEY if person else "Ordinary",
            is_person=person,
            created_by=staff,
        )
        extra = {}
        if removed:
            extra.update(removed_at=timezone.now(), removed_by=staff, removal_reason="Removed")
        return LinkAttachment.objects.create(
            request=ticket, link=link, is_person=person, added_by=staff, **extra
        )

    return SimpleNamespace(
        staff=staff,
        ticket=ticket,
        category=category,
        grant=grant,
        answer=answer,
        attach=attach,
        form=form,
        context=Context(staff, frozenset({"facts", "patient"}), 72),
    )


@transaction.atomic
def read(context, kind="answer", key="reference", number=NUMBER):
    return read_value(
        replace(context, user=hold_actor(context.user)),
        {"number": number, "kind": kind, "key": key},
    )


def assert_disclosed(case, result, target, value, action, obj, fields):
    assert result.ticket == result.record == case.ticket
    assert result.target == target
    assert result.data == {
        "value": value,
        "url": "https://lab.example" + reverse("desk:request-detail", args=[case.ticket.pk]),
    }
    event = AuditEvent.objects.get(action=action)
    assert event.actor == case.staff
    assert event.object_type == obj._meta.label_lower and event.object_id == str(obj.pk)
    assert event.after == {**fields, "assistant_connection_id": case.context.connection_id}
    assert not event.before and not event.reason


@pytest.mark.parametrize("marked, captured", [(True, False), (False, True)])
def test_each_mark_protects_a_single_named_answer(case, marked, captured):
    row = case.answer(marked=marked, captured=captured)
    case.answer("second", value="Another answer")
    case.attach()
    result = read(case.context)
    assert_disclosed(
        case,
        result,
        row,
        ANSWER,
        FORM_EVENT,
        case.form,
        {"request_id": case.ticket.pk, "field": row.key, "value_id": row.pk},
    )
    assert not AuditEvent.objects.filter(action=LINK_EVENT).exists()


@pytest.mark.parametrize("keys", [{}, {"synthetic": b"A" * 32}])
def test_system_key_selects_only_an_active_person_link(case, settings, keys):
    settings.DATA_ENCRYPTION_KEYS = keys
    attachment = case.attach()
    result = read(case.context, "person_key", "registry")
    assert_disclosed(
        case,
        result,
        attachment,
        PERSON_KEY,
        LINK_EVENT,
        attachment.link,
        {"request": case.ticket.pk, "attachment": attachment.pk},
    )
    for key in (PERSON_KEY, "Masked", str(attachment.pk), "unknown"):
        with pytest.raises(Unavailable):
            read(case.context, "person_key", key)
    assert AuditEvent.objects.filter(action=LINK_EVENT).count() == 1


def test_cleared_superseded_and_unmarked_answers_are_unavailable(case):
    row = case.answer()
    FieldValue.objects.filter(pk=row.pk).update(superseded_at=timezone.now())
    case.answer("cleared", value=None)
    case.answer("ordinary", marked=False, captured=False)
    for key in ("reference", "cleared", "ordinary", ANSWER, "unknown"):
        with pytest.raises(Unavailable):
            read(case.context, key=key)
    assert not AuditEvent.objects.filter(action=FORM_EVENT).exists()


def test_missing_or_out_of_scope_has_no_reveal_event(case):
    case.answer()
    case.attach(removed=True)
    case.attach(person=False)
    with pytest.raises(Unavailable):
        read(case.context, "person_key", "registry")
    with pytest.raises(Unavailable):
        read(case.context, number="REQ-000043")
    with pytest.raises(Unavailable):
        read(case.context, kind="other")
    for context in [
        replace(case.context, classes=frozenset({"facts", "text", "links", "contacts"})),
        replace(case.context, connection_id=None),
    ]:
        with pytest.raises(Unavailable):
            read(context)
    case.category.is_restricted = True
    case.category.save()
    with pytest.raises(Unavailable):
        read(case.context)
    case.category.is_restricted = False
    case.category.save()
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    with pytest.raises(Unavailable):
        read(case.context)
    assert not AuditEvent.objects.filter(action__in=(LINK_EVENT, FORM_EVENT)).exists()


def test_expired_grant_emergency_use_and_portal_never_authorize(case):
    case.answer()
    case.attach()
    now = timezone.now()
    CapabilityEnd.objects.create(
        user=case.staff, permission=case.grant, ends_at=now - timedelta(days=1)
    )
    case.staff.user_permissions.add(permission("use_emergency_access"))
    use = EmergencyAccess.objects.create(
        ticket=case.ticket,
        user=case.staff,
        kind="patient_information",
        reason="other",
        explanation="Synthetic use",
        started_at=now - timedelta(minutes=1),
        ends_at=now + timedelta(minutes=5),
    )
    assert patient_grant(case.staff, case.ticket.pk) == use
    portal = User.objects.create_user(
        "visitor", "visitor@example.invalid", client=Client.objects.create(name="Example")
    )
    for context in [case.context, replace(case.context, user=portal)]:
        with pytest.raises(Unavailable):
            read(context)
        with pytest.raises(Unavailable):
            read(context, "person_key", "registry")
    assert not AuditEvent.objects.filter(action__in=(LINK_EVENT, FORM_EVENT)).exists()


@pytest.mark.django_db(transaction=True)
def test_rechecks_scope_after_waiting_for_a_category_change(case):
    case.answer()
    pid = Future()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            RequestCategory.objects.filter(pk=case.category.pk).update(is_restricted=True)
            worker = pool.submit(on_database_connection, pid, lambda: read(case.context))
            assert waits_for_this_transaction(pid.result(5), worker)
        with pytest.raises(Unavailable):
            worker.result(10)
    assert not AuditEvent.objects.filter(action=FORM_EVENT).exists()
