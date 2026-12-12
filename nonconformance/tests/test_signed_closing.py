"""Closing a CAPA and closing a nonconformance is a signature: a sign-off (meaning Approved) by a
supervisor who is not the owner over the record as closed and the closing note, kept as a signed
closing that is never changed or deleted. What the sign-off holds and what the page showed, the
refusals before and after the password, the numbers across a reopening, the Closing panel, the
audit event, a legacy record closed before closings were signed, the seed and the migration that
cannot be reversed while a closing exists. Every test runs for both kinds of record. All data is
synthetic."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts import confirmation
from accounts.models import SignInEvent, User
from core import signoffs
from core.models import AuditEvent, LabModule, SignOff, SignOffMeaning
from links.models import ExternalRecordLink, ExternalSystem
from nonconformance import capa_services, services, signing
from nonconformance.models import (
    Capa,
    CapaClosing,
    CapaStatus,
    Nonconformance,
    NonconformanceClosing,
    PlanApproval,
    Status,
)
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_capa_services import add as add_capa_action
from nonconformance.tests.test_capa_services import approve as approve_plan
from nonconformance.tests.test_capa_services import (
    check,
    cur,
    finish,
    investigate,
    make_nc,
    submit,
    verify,
)
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper

pytestmark = pytest.mark.django_db

NOTE = "Checked everything on the page and it is complete."
MARKER = "TAMPER-MARKER-7"
RECORD_KEYS = {"closing", "sign_off", "meaning", "signer_roles", "signed_at", "checksum"}


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def failed_signings():
    from core.models import SigningAttempts

    return sum(SigningAttempts.objects.values_list("failures", flat=True))


def nothing_signed():
    return (
        CapaClosing.objects.count(),
        NonconformanceClosing.objects.count(),
        SignOff.objects.filter(content__contains='"closing"').count(),
    )


# ------------------------------------------------------------------------------ the two kinds


class Kind:
    """What differs between a CAPA and a nonconformance, behind one interface. `owner` is the
    account that owns the record, `closer` a supervisor who does not and `other` another one."""

    def __init__(self, world):
        self.w = world
        self.owner, self.closer, self.other = world.agent, world.lead2, world.lead
        self.actor_who_works = world.agent

    @property
    def pk(self):
        return self.record().pk

    def url(self):
        return reverse(self.close_url, args=[self.pk])

    def detail_url(self):
        return reverse(self.detail_url_name, args=[self.pk])

    def facts(self):
        return self.facts_of(self.record())

    def digest(self, signer):
        return signing.facts_digest(self.facts(), fresh(signer))

    def closings(self):
        return list(self.closing_model.objects.filter(**{self.fk: self.pk}).order_by("number"))

    def sign_offs(self):
        return list(signoffs.for_record(self.record_type, self.pk))

    def closing_sign_offs(self):
        return [so for so in self.sign_offs() if "closing" in signoffs.signed(so)["record"]]

    def new_closing(self, number, sign_off):
        return self.closing_model.objects.create(
            **{self.fk: self.record()}, number=number, sign_off_id=sign_off.pk
        )

    def sign_something(self, *, record_id=None, meaning=SignOffMeaning.APPROVED, number=99):
        with transaction.atomic():
            return signoffs.sign(
                signer=self.closer,
                meaning=meaning,
                record_type=self.record_type,
                record_id=self.pk if record_id is None else record_id,
                facts={
                    self.facts_key: {"id": self.pk},
                    "closing": {"number": number, "note": MARKER},
                },
            )


class CapaKind(Kind):
    key = "capa"
    facts_key = "capa"
    record_type = "nonconformance.capa"
    close_url = "nonconformance:capa-close"
    detail_url_name = "nonconformance:capa-detail"
    event = "capa.closed"
    success = "CAPA closed and signed."
    closing_model = CapaClosing
    fk = "capa"
    stale = capa_services.STALE
    closed_status = CapaStatus.CLOSED

    def __init__(self, world, *, legacy=False):
        super().__init__(world)
        investigate(world)
        world.action = add_capa_action(world, description="Retrain the receiving bench.")
        submit(world)
        approve_plan(world)
        finish(world)
        if legacy:
            from nonconformance.tests.test_recurrence import legacy_verification

            legacy_verification(world)
        else:
            verify(world)
        world.nc = make_nc(world)
        world.link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=world.agent,
            capa=cur(world),
            expected_revision=cur(world).revision,
            nc=world.nc,
        )
        capa_services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=world.agent,
            capa=cur(world),
            expected_revision=cur(world).revision,
            status=CapaStatus.EFFECTIVENESS_CHECK,
        )
        check(world, note="No mislabelled tubes in a month of samples.")
        self.action_texts = ["Retrain the receiving bench."]
        self.effectiveness_note = "No mislabelled tubes in a month of samples."

    def record(self):
        return cur(self.w)

    def facts_of(self, record):
        return capa_services.closing_facts(record)

    def close(self, actor=None, note=NOTE, **extra):
        record = self.record()
        return capa_services.close(
            actor=actor or self.closer,
            capa=record,
            expected_revision=record.revision,
            note=note,
            **extra,
        )

    def reopen(self):
        record = self.record()
        return capa_services.reopen(
            actor=self.other, capa=record, expected_revision=record.revision, reason="Repeated."
        )

    def to_closable(self):
        record = self.record()
        if record.status != CapaStatus.EFFECTIVENESS_CHECK:
            capa_services.change_status(
                reason="Move to the next stage of the investigation.",
                actor=self.owner,
                capa=record,
                expected_revision=record.revision,
                status=CapaStatus.EFFECTIVENESS_CHECK,
            )
        if not self.record().effectiveness:
            check(self.w, note=self.effectiveness_note)

    def set_owner(self, owner):
        record = self.record()
        capa_services.set_owner(
            reason="Assign someone to investigate.",
            actor=self.other,
            capa=record,
            expected_revision=record.revision,
            owner=owner,
        )

    def bump(self):
        """Any change to the record: its revision moves on."""
        self.set_owner(self.w.tech)

    def change_person(self):
        User.objects.filter(pk=self.w.tech.pk).update(first_name="Sam", last_name="Rivera")

    def change_linked(self):
        Nonconformance.objects.filter(pk=self.w.nc.pk).update(title="A title changed since")

    def legacy_close(self):
        Capa.objects.filter(pk=self.pk).update(
            status=CapaStatus.CLOSED,
            closed_at=timezone.now(),
            closed_by=self.closer,
            closure_note="Closed long ago.",
        )

    def is_closed(self):
        return self.record().status == CapaStatus.CLOSED

    def extra_sign_offs(self):
        """A sign-off of another kind of the same CAPA: its plan's approval."""
        return [PlanApproval.objects.get(capa=self.record()).sign_off_id]


class NcKind(Kind):
    key = "nc"
    facts_key = "nonconformance"
    record_type = "nonconformance.nonconformance"
    close_url = "nonconformance:close"
    detail_url_name = "nonconformance:detail"
    event = "nonconformance.closed"
    success = "Nonconformance closed and signed."
    closing_model = NonconformanceClosing
    fk = "nonconformance"
    stale = services.STALE

    def __init__(self, world, ticket):
        super().__init__(world)
        self.ticket = ticket
        nc = services.raise_nonconformance(
            actor=world.lead,
            title="Freezer alarm not answered",
            description="The alarm on freezer F-TEST-02 sounded overnight.",
            source="equipment",
            severity="major",
            owner=world.agent,
        )
        self.nc_pk = nc.pk
        action = services.add_action(
            reason="Address the cause found in the review.",
            actor=world.lead,
            nc=nc,
            expected_revision=nc.revision,
            description="Put the on-call phone on the alarm list.",
            assignee=world.tech,
            due_on=timezone.localdate() + timedelta(days=3),
        )
        nc = fresh(nc)
        services.finish_action(
            actor=world.tech,
            nc=nc,
            expected_revision=nc.revision,
            action=action,
            done=True,
            note="Phone added on 2 December.",
        )
        nc = fresh(nc)
        services.link_ticket(
            reason="The ticket reports the same incident.",
            actor=world.lead,
            nc=nc,
            expected_revision=nc.revision,
            request=ticket,
        )
        nc = fresh(nc)
        system = ExternalSystem.objects.get(key="lis")
        self.external = services.link_record(
            reason="Include the record reviewed.",
            actor=world.lead,
            nc=nc,
            expected_revision=nc.revision,
            system=system,
            record_type="order",
            identifier="ORD-SYN-0042",
            role="reviewed",
            display_label="Order ORD-SYN-0042",
        )
        nc = fresh(nc)
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=world.agent,
            nc=nc,
            expected_revision=nc.revision,
            status=Status.VERIFICATION,
        )
        nc = services.record_impact(
            reason="Document the results review.",
            actor=world.agent,
            nc=nc,
            expected_revision=nc.revision,
            impact="none",
            impact_assessment="No reported results were involved.",
        )
        self.effectiveness_note = "The alarm list was tested on three nights."
        nc = services.record_effectiveness(
            actor=world.agent,
            nc=nc,
            expected_revision=nc.revision,
            result="effective",
            note=self.effectiveness_note,
        )
        capa_services.record_no_capa(
            actor=world.agent, nc=nc, expected_revision=nc.revision, note="A one-off."
        )
        self.action_texts = ["Put the on-call phone on the alarm list."]

    def record(self):
        return Nonconformance.objects.get(pk=self.nc_pk)

    def facts_of(self, record):
        return services.closing_facts(record)

    def close(self, actor=None, note=NOTE, **extra):
        record = self.record()
        return services.close(
            actor=actor or self.closer,
            nc=record,
            expected_revision=record.revision,
            note=note,
            **extra,
        )

    def reopen(self):
        record = self.record()
        return services.reopen(
            actor=self.other, nc=record, expected_revision=record.revision, reason="Repeated."
        )

    def to_closable(self):
        record = self.record()
        if record.status != Status.VERIFICATION:
            services.change_status(
                reason="Move to the next stage of the investigation.",
                actor=self.owner,
                nc=record,
                expected_revision=record.revision,
                status=Status.VERIFICATION,
            )
        record = self.record()
        if not record.effectiveness:
            services.record_effectiveness(
                actor=self.owner,
                nc=record,
                expected_revision=record.revision,
                result="effective",
                note=self.effectiveness_note,
            )

    def set_owner(self, owner):
        record = self.record()
        services.set_owner(
            reason="Assign someone to investigate.",
            actor=self.other,
            nc=record,
            expected_revision=record.revision,
            owner=owner,
        )

    def bump(self):
        self.set_owner(self.w.tech)

    def change_person(self):
        User.objects.filter(pk=self.w.tech.pk).update(first_name="Sam", last_name="Rivera")

    def change_linked(self):
        ExternalRecordLink.objects.filter(pk=self.external.link_id).update(
            display_label="A label changed since"
        )

    def legacy_close(self):
        Nonconformance.objects.filter(pk=self.pk).update(
            status=Status.CLOSED,
            closed_at=timezone.now(),
            closed_by=self.closer,
            closure_note="Closed long ago.",
        )

    def is_closed(self):
        return self.record().status == Status.CLOSED

    def extra_sign_offs(self):
        return []


@pytest.fixture(params=["capa", "nc"])
def kind(request, ctx, plain_ticket):  # noqa: F811
    if request.param == "capa":
        return CapaKind(ctx)
    return NcKind(ctx, plain_ticket)


@pytest.fixture
def signed(kind):
    """The record closed once through the service, with the facts it signed read just before."""
    facts = kind.facts()
    kind.close()
    return SimpleNamespace(facts=facts, sign_off=kind.closing_sign_offs()[-1])


def page_of(response):
    """The page's main part, apart from the help drawer, which names these notices too."""
    page = response.content.decode()
    return page[page.index("<main") : page.index("</main>")]


def hidden(response):
    return {field.name: field.value() for field in response.context["form"].hidden_fields()}


def post_page(client, kind, *, note=NOTE, password=PASSWORD, **over):
    """Draw the closing page, then post what it carries with the note and the password."""
    drawn = client.get(kind.url())
    assert drawn.status_code == 200
    data = {
        **hidden(drawn),
        "note": note,
        "confirm_username": kind.closer.username,
        confirmation.PASSWORD_FIELD: password,
        **over,
    }
    return client.post(kind.url(), data)


# ------------------------------------------------------------------------------ the signature


def test_closing_writes_the_signoff_and_the_closing(kind, signed):
    record = kind.record()
    sign_off = signed.sign_off
    assert kind.is_closed()
    assert sign_off.meaning == SignOffMeaning.APPROVED == "approved"
    assert sign_off.signed_by_id == kind.closer.pk
    assert (sign_off.record_type, sign_off.record_id) == (kind.record_type, record.pk)
    assert signoffs.intact(sign_off)
    assert signoffs.signed(sign_off)["record"] == {
        **signed.facts,
        "closing": {"number": 1, "note": NOTE},
    }
    [closing] = kind.closings()
    assert (closing.number, closing.sign_off_id) == (1, sign_off.pk)
    assert record.closed_at == sign_off.signed_at
    assert record.closed_by_id == kind.closer.pk and record.closure_note == NOTE


def test_the_signed_facts_hold_what_the_record_showed(kind, signed):
    text = str(signed.facts)
    for description in kind.action_texts:
        assert description in text
    assert kind.effectiveness_note in text


def test_linked_tickets_are_never_signed(kind, signed, restricted_category):
    if kind.key != "nc":
        pytest.skip("Only a nonconformance links tickets.")
    content = signed.sign_off.content
    ticket = kind.ticket
    assert ticket.number not in content and ticket.subject not in content
    assert "ticket" not in str(signed.facts).lower()


def test_a_restricted_ticket_is_not_in_the_signed_facts_either(kind, restricted_category):
    if kind.key != "nc":
        pytest.skip("Only a nonconformance links tickets.")
    type(kind.ticket).objects.filter(pk=kind.ticket.pk).update(category=restricted_category)
    kind.close()
    [sign_off] = kind.closing_sign_offs()
    assert kind.ticket.number not in sign_off.content
    assert kind.ticket.subject not in sign_off.content


def test_the_audit_event_carries_the_signature(kind, signed):
    [event] = AuditEvent.objects.filter(action=kind.event)
    assert RECORD_KEYS <= set(event.after)
    sign_off = signed.sign_off
    assert event.after["closing"] == 1
    assert event.after["sign_off"] == sign_off.pk
    assert event.after["meaning"] == "approved"
    assert event.after["signer_roles"] == sign_off.signer_roles
    assert event.after["signed_at"] == sign_off.signed_at.isoformat()
    assert event.after["checksum"] == sign_off.checksum
    assert event.actor_id == kind.closer.pk


def test_history_names_the_signed_closing(client, kind, signed):
    client.force_login(kind.closer)
    page = page_of(client.get(kind.detail_url()))
    history = page[page.index('id="history-heading"') :]
    assert "Signed closing 1" in history


# ------------------------------------------------------------------------------ the numbers


def test_closings_are_numbered_and_kept_across_a_reopening(client, kind):
    kind.close()
    first = kind.closing_sign_offs()[0]
    kind.reopen()
    assert [closing.number for closing in kind.closings()] == [1]
    assert not kind.is_closed()
    kind.to_closable()
    kind.close(note="Closed again after the repeat.")
    assert [closing.number for closing in kind.closings()] == [1, 2]
    second = kind.closing_sign_offs()[1]
    assert first.pk != second.pk and signoffs.intact(first) and signoffs.intact(second)
    assert signoffs.signed(second)["record"]["closing"]["number"] == 2

    client.force_login(kind.closer)
    page = page_of(client.get(kind.detail_url()))
    newest, earlier = page.index("Signed closing 2"), page.index("Signed closing 1")
    assert newest < earlier  # newest first
    assert "Signed closing 1, reopened afterwards" in page
    assert "Signed closing 2, reopened afterwards" not in page
    assert all(closing.intact for closing in client.get(kind.detail_url()).context["closings"])

    kind.reopen()
    page = page_of(client.get(kind.detail_url()))
    assert "Signed closing 1, reopened afterwards" in page
    assert "Signed closing 2, reopened afterwards" in page
    assert len(kind.closings()) == 2


def test_the_database_refuses_to_change_or_delete_a_closing(kind, signed):
    [closing] = kind.closings()
    for attempt in (
        lambda: kind.closing_model.objects.filter(pk=closing.pk).update(number=7),
        lambda: kind.closing_model.objects.filter(pk=closing.pk).delete(),
    ):
        with pytest.raises(DatabaseError, match="cannot be changed or deleted"):
            with transaction.atomic():
                attempt()
    assert kind.closings() == [closing]


def test_a_signoff_cannot_be_rewritten(kind, signed):
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            SignOff.objects.filter(pk=signed.sign_off.pk).update(content="{}")


# ------------------------------------------------------------------------------ who may sign


def test_the_owner_may_not_sign_even_as_a_supervisor(client, kind):
    kind.set_owner(kind.other)
    client.force_login(kind.other)
    before = nothing_signed()
    refused = client.get(kind.url())
    assert refused.status_code == 302 and refused.url == kind.detail_url()
    posted = client.post(
        kind.url(),
        {
            "expected_revision": kind.record().revision,
            "shown_digest": kind.digest(kind.other),
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert posted.status_code == 200 and "You own this" in page_of(posted)
    assert failed_signings() == 0
    with pytest.raises(ValidationError):
        kind.close(actor=kind.other)
    assert nothing_signed() == before and not kind.is_closed()


@pytest.mark.parametrize("who", ["owner", "bystander"])
def test_a_non_supervisor_gets_403_on_get_and_post(client, kind, who):
    user = kind.owner if who == "owner" else kind.w.tech
    client.force_login(user)
    before = nothing_signed()
    assert client.get(kind.url()).status_code == 403
    data = {
        "expected_revision": kind.record().revision,
        "shown_digest": "0" * 64,
        "note": NOTE,
        "confirm_username": kind.closer.username,
        confirmation.PASSWORD_FIELD: PASSWORD,
    }
    assert client.post(kind.url(), data).status_code == 403
    assert nothing_signed() == before and not kind.is_closed()


def test_a_non_supervisor_posting_from_an_earlier_revision_sees_the_stale_page(client, kind):
    client.force_login(kind.owner)
    revision = kind.record().revision
    response = client.post(
        kind.url(),
        {"expected_revision": revision - 1, "shown_digest": "0" * 64, "note": NOTE},
    )
    page = page_of(response)
    assert response.status_code == 200 and escape(kind.stale) in page
    assert confirmation.PASSWORD_FIELD not in page
    assert response.context["form"]["note"].value() == NOTE
    assert not kind.is_closed()


def test_a_portal_account_is_refused_like_the_other_pages(client, kind, portal):
    client.force_login(portal)
    expected = client.get(kind.detail_url()).status_code
    assert expected in (403, 404)
    assert client.get(kind.url()).status_code == expected
    assert client.post(kind.url(), {"note": NOTE}).status_code == expected
    assert nothing_signed() == (0, 0, 0)


def test_with_the_module_off_the_page_does_not_exist(client, kind):
    client.force_login(kind.closer)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    assert client.get(kind.url()).status_code == 404
    assert client.post(kind.url(), {"note": NOTE}).status_code == 404
    assert nothing_signed() == (0, 0, 0)


# ------------------------------------------------------------------------------ the page signs


def test_the_page_signs_what_it_shows(client, kind):
    client.force_login(kind.closer)
    drawn = client.get(kind.url())
    page = page_of(drawn)
    assert "What you sign" in page
    for description in kind.action_texts:
        assert escape(description) in page
    assert escape(kind.effectiveness_note) in page
    shown = drawn.context["facts"]
    assert shown == kind.facts()
    assert drawn.context["form"]["shown_digest"].value() == kind.digest(kind.closer)

    response = client.post(
        kind.url(),
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert response.status_code == 302 and response.url == kind.detail_url()
    assert kind.success in [str(m) for m in response.wsgi_request._messages]
    [sign_off] = kind.closing_sign_offs()
    stored = signoffs.signed(sign_off)["record"]
    assert stored == {**shown, "closing": {"number": 1, "note": NOTE}}
    assert sign_off.signed_by_id == kind.closer.pk and kind.is_closed()


def test_the_closed_page_shows_the_same_values_the_signoff_stores(client, kind, signed):
    client.force_login(kind.closer)
    page = page_of(client.get(kind.detail_url()))
    assert "What was signed" in page
    for description in kind.action_texts:
        assert escape(description) in page
    assert escape(kind.effectiveness_note) in page
    assert signed.sign_off.checksum in page
    assert all(closing.intact for closing in client.get(kind.detail_url()).context["closings"])


def test_a_changed_password_refuses_the_signing(kind):
    stored = fresh(kind.closer).password
    with pytest.raises(ValidationError) as refused:
        kind.close(password_hash=stored + "x")
    assert refused.value.message_dict == {confirmation.PASSWORD_FIELD: [signing.PASSWORD_CHANGED]}
    assert nothing_signed() == (0, 0, 0) and not kind.is_closed()
    kind.close(password_hash=stored)
    assert kind.is_closed()


def test_a_different_checksum_refuses_the_signing_in_the_service(kind):
    with pytest.raises(ValidationError) as refused:
        kind.close(shown_digest="0" * 64)
    assert signing.SIGNED_CHANGED in refused.value.messages
    assert nothing_signed() == (0, 0, 0) and not kind.is_closed()
    kind.close(shown_digest=kind.digest(kind.closer))
    assert kind.is_closed()


@pytest.mark.parametrize("change", ["person", "linked", "signer"])
def test_what_changed_since_the_page_was_drawn_is_refused_and_redrawn(client, kind, change):
    client.force_login(kind.closer)
    drawn = client.get(kind.url())
    old_digest = drawn.context["form"]["shown_digest"].value()
    revision = kind.record().revision
    if change == "person":
        kind.change_person()
    elif change == "linked":
        kind.change_linked()
    else:
        User.objects.filter(pk=kind.closer.pk).update(first_name="Quinn", last_name="Adler")
    assert kind.record().revision == revision  # nothing the revision covers
    assert kind.digest(kind.closer) != old_digest
    failures = failed_signings()

    refused = client.post(
        kind.url(),
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    page = page_of(refused)
    assert refused.status_code == 200
    assert "Not signed" in page and escape(signing.SIGNED_CHANGED) in page
    assert nothing_signed() == (0, 0, 0) and not kind.is_closed()
    assert failed_signings() == failures
    form = refused.context["form"]
    assert form["note"].value() == NOTE
    assert form["shown_digest"].value() == kind.digest(kind.closer) != old_digest
    if change == "person":
        assert "Sam Rivera" in page
    if change == "signer":
        assert "Quinn Adler" in page

    signed_again = client.post(
        kind.url(),
        {
            **hidden(refused),
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert signed_again.status_code == 302 and kind.is_closed()
    [sign_off] = kind.closing_sign_offs()
    assert "Quinn Adler" in sign_off.signer_name or change != "signer"


def test_a_stale_revision_is_refused_before_the_password_is_checked(client, kind):
    client.force_login(kind.closer)
    drawn = client.get(kind.url())
    kind.bump()
    failures = failed_signings()
    refused = client.post(
        kind.url(),
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: "not checked at all",
        },
    )
    page = page_of(refused)
    assert refused.status_code == 200 and escape(kind.stale) in page
    assert "Not signed" in page and "Incorrect password." not in page
    assert refused.context["form"]["note"].value() == NOTE
    assert failed_signings() == failures
    assert nothing_signed() == (0, 0, 0) and not kind.is_closed()
    redrawn = hidden(refused)
    assert redrawn["expected_revision"] == kind.record().revision
    assert redrawn["shown_digest"] == kind.digest(kind.closer)


def test_a_wrong_password_is_refused_on_its_field_and_counts(client, kind):
    client.force_login(kind.closer)
    failures = failed_signings()
    response = post_page(client, kind, password="wrong")
    form = response.context["form"]
    assert response.status_code == 200
    assert confirmation.PASSWORD_FIELD in form.errors
    assert "Incorrect password." in page_of(response)
    assert form["note"].value() == NOTE
    assert SignInEvent.objects.filter(kind="signing_refused").exists()
    assert failed_signings() == failures + 1
    assert nothing_signed() == (0, 0, 0) and not kind.is_closed()
    assert post_page(client, kind).status_code == 302 and kind.is_closed()


def test_a_missing_password_signs_nothing(client, kind):
    client.force_login(kind.closer)
    response = post_page(client, kind, password="")
    assert response.status_code == 200 and not kind.is_closed()
    assert nothing_signed() == (0, 0, 0)


def test_a_record_that_cannot_close_now_is_refused_before_the_password(client, kind):
    client.force_login(kind.closer)
    drawn = client.get(kind.url())
    kind.close()
    kind.reopen()  # not closable again until its check is made once more
    failures = failed_signings()
    response = client.post(
        kind.url(),
        {
            **hidden(drawn),
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: "not checked at all",
        },
    )
    assert response.status_code == 200 and "Not signed" in page_of(response)
    assert failed_signings() == failures and len(kind.closings()) == 1


# ------------------------------------------------------------------------------ the Closing panel


def test_a_stored_signoff_that_is_not_the_closing_is_not_shown_as_signed(client, kind, signed):
    client.force_login(kind.closer)
    # The page's own help also says "Does not match": count what the closings add.
    baseline = page_of(client.get(kind.detail_url())).count("Does not match")
    wrong_record = kind.sign_something(record_id=kind.pk + 1000, number=2)
    wrong_meaning = kind.sign_something(meaning=SignOffMeaning.REVIEWED, number=3)
    wrong_number = kind.sign_something(number=99)
    pointed = [wrong_record, wrong_meaning, wrong_number]
    others = [SimpleNamespace(pk=pk) for pk in kind.extra_sign_offs()]
    for number, sign_off in enumerate(pointed + others, start=2):
        kind.new_closing(number, sign_off)
    response = client.get(kind.detail_url())
    page = page_of(response)
    bad = len(pointed) + len(others)
    assert page.count("Does not match") == baseline + bad
    assert MARKER not in page
    assert [closing.intact for closing in response.context["closings"]] == [False] * bad + [True]


# ------------------------------------------------------------------------------ before signing


def test_a_record_closed_before_closings_were_signed_can_be_reopened_and_signed(client, kind):
    kind.legacy_close()
    assert kind.closings() == []
    client.force_login(kind.closer)
    page = page_of(client.get(kind.detail_url()))
    assert "Closed before closings were signed" in page
    assert "Signed closing" not in page.split('id="history-heading"')[0]
    kind.reopen()
    kind.to_closable()
    kind.close()
    assert [closing.number for closing in kind.closings()] == [1]
    page = page_of(client.get(kind.detail_url()))
    assert "Closed before closings were signed" not in page
    assert "Signed closing 1" in page
    assert all(closing.intact for closing in client.get(kind.detail_url()).context["closings"])


# ------------------------------------------------------------------------------ the seed


def test_the_seed_leaves_a_closed_nonconformance_with_an_intact_signed_closing(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    nc = Nonconformance.objects.get(title="Report sent to a former project contact")
    assert nc.status == Status.CLOSED
    [closing] = signing.closings(
        NonconformanceClosing.objects.filter(nonconformance=nc),
        services.SIGNED_RECORD,
        nc.pk,
        "nonconformance",
    )
    assert closing.number == 1 and closing.intact
    assert closing.sign_off.signed_at == nc.closed_at
    assert closing.sign_off.signed_by_id == nc.closed_by_id
    assert closing.signed["closing"]["note"] == nc.closure_note
    [event] = AuditEvent.objects.filter(action="nonconformance.closed", object_id=str(nc.pk))
    assert event.after["sign_off"] == closing.sign_off.pk


# ------------------------------------------------------------------------------ the migration


def test_the_migration_cannot_be_reversed_while_a_closing_exists(kind, signed):
    [closing] = kind.closings()
    with pytest.raises(DatabaseError, match="cannot be reversed"), transaction.atomic():
        # A CAPA with a closing also has a planned check, which migration 0008 refuses to reverse
        # first; the nonconformance case reaches 0006 itself. Reversing it alters tables this
        # test's rows still hold deferred triggers on.
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0005_capa_verification")])
    assert (
        MigrationRecorder(connection)
        .migration_qs.filter(app="nonconformance", name="0006_signed_closings")
        .exists()
    )
    assert kind.closings() == [closing]
    with pytest.raises(DatabaseError, match="cannot be changed or deleted"), transaction.atomic():
        kind.closing_model.objects.filter(pk=closing.pk).delete()
