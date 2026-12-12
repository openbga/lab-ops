"""What an internal audit examined (pages): the forms of the audit page, who is offered them and
when, a stale form drawn again with its typing, tickets shown only to readers who may open them,
the page while a module is off, removal from a form drawn before another removal, and the link
page that lists the audits that examined a record. Synthetic data only."""

import pytest
from django.urls import reverse
from django.utils.html import escape

from core.models import LabModule
from internal_audits import services
from internal_audits.models import ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import NOTE, add, record_args
from internal_audits.tests.test_pages import form_inputs, main, text, url
from links import services as link_services

pytestmark = pytest.mark.django_db

TICKET_SUBJECT = "Synthetic subject ALPHA"


def history(response):
    page = text(response)
    start = page.index('id="history-heading"')
    return page[start:]


def open_form(client, user, name, *args):
    client.force_login(user)
    response = client.get(url(name, *args))
    assert response.status_code == 200, (name, response.status_code)
    return form_inputs(response)


# --- 1. who and when ----------------------------------------------------------------------------


class TestForms:
    def test_an_auditor_adds_a_ticket_through_the_form(self, client, running, aud, make_ticket):
        ticket = make_ticket()
        drawn = open_form(client, aud, "examined-add", running.pk)
        response = client.post(
            url("examined-add", running.pk),
            {**drawn, "kind": "ticket", "number": ticket.number, "note": NOTE},
        )
        assert response.status_code == 302
        assert response["Location"].startswith(url("detail", running.pk))
        (row,) = ExaminedRecord.objects.all()
        assert row.request == ticket and row.note == NOTE and row.added_by == aud

    def test_an_auditor_adds_a_quality_record_and_a_document_through_the_form(
        self, client, running, aud, sup, make_document, make_ticket
    ):
        from nonconformance import services as nc_services

        nc = nc_services.raise_nonconformance(
            actor=sup, title="Jam", description="Two jams.", source="equipment", severity="minor"
        )
        document = make_document()
        drawn = open_form(client, aud, "examined-add", running.pk)
        for kind, number in (("quality", nc.number), ("document", document.number)):
            drawn["expected_revision"] = fresh(running).revision
            response = client.post(
                url("examined-add", running.pk),
                {**drawn, "kind": kind, "number": number, "note": ""},
            )
            assert response.status_code == 302, kind
        assert sorted(ExaminedRecord.objects.values_list("kind", flat=True)) == [
            "document",
            "nonconformance",
        ]

    def test_a_missing_number_shows_the_one_message_and_keeps_the_typing(
        self, client, running, aud, make_ticket
    ):
        secret = make_ticket(restricted=True)
        drawn = open_form(client, aud, "examined-add", running.pk)
        response = client.post(
            url("examined-add", running.pk),
            {**drawn, "kind": "ticket", "number": secret.number, "note": NOTE},
        )
        assert response.status_code == 200
        body = main(response)
        assert escape(services.NO_TICKET) in body
        assert secret.number in body and NOTE in body  # what the reader typed is theirs
        assert not ExaminedRecord.objects.exists()

    def test_an_auditor_adds_a_record_in_another_system_through_the_form(
        self, client, running, aud, lis
    ):
        drawn = open_form(client, aud, "examined-record", running.pk)
        response = client.post(
            url("examined-record", running.pk),
            {
                **drawn,
                "system": lis.pk,
                "record_type": "order",
                "identifier": "ORD-TEST-000202",
                "display_label": "",
                "note": "Dates.",
            },
        )
        assert response.status_code == 302
        (row,) = ExaminedRecord.objects.all()
        assert row.link.identifier == "ORD-TEST-000202" and row.kind == "record"

    def test_a_person_level_type_is_not_offered_and_not_accepted(self, client, running, aud, lis):
        drawn = open_form(client, aud, "examined-record", running.pk)
        response = client.post(
            url("examined-record", running.pk),
            {**drawn, "system": lis.pk, "record_type": "patient", "identifier": "PT-1"},
        )
        assert response.status_code == 200
        assert not ExaminedRecord.objects.exists()

    @pytest.mark.parametrize("name", ["examined-add", "examined-record", "files-add"])
    @pytest.mark.parametrize("who", ["aud2", "sup2", "tech", "manager", "no_role", "portal"])
    def test_nobody_but_an_auditor_opens_the_forms(self, client, running, request, name, who):
        client.force_login(request.getfixturevalue(who))
        assert client.get(url(name, running.pk)).status_code == 403
        assert client.post(url(name, running.pk), {}).status_code == 403
        assert not ExaminedRecord.objects.exists()

    @pytest.mark.parametrize("name", ["examined-add", "examined-record", "files-add"])
    def test_a_planned_audit_does_not_offer_the_forms(self, client, planned_audit, sup, name):
        client.force_login(sup)
        assert client.get(url(name, planned_audit.pk)).status_code == 302

    @pytest.mark.parametrize("name", ["examined-add", "examined-record", "files-add"])
    @pytest.mark.parametrize("fixture", ["reported_audit", "closed_audit"])
    def test_a_reported_or_closed_audit_does_not_offer_the_forms(
        self, client, request, sup, make_ticket, name, fixture
    ):
        audit = request.getfixturevalue(fixture)
        client.force_login(sup)
        assert client.get(url(name, audit.pk)).status_code == 302
        before = (ExaminedRecord.objects.count(), fresh(audit).revision)
        response = client.post(
            url(name, audit.pk),
            {
                "expected_revision": before[1],
                "kind": "ticket",
                "number": make_ticket().number,
                "description": "x",
            },
        )
        assert response.status_code in (200, 302)
        assert (ExaminedRecord.objects.count(), fresh(audit).revision) == before

    def test_an_auditor_without_a_statement_is_not_offered_the_forms(
        self, client, make_audit, aud, sup
    ):
        audit = make_audit(auditors=[aud])
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
        client.force_login(aud)
        assert client.get(url("examined-add", audit.pk)).status_code == 302
        assert services.NOT_STATED in text(client.get(url("detail", audit.pk)))

    def test_a_stale_form_is_drawn_again_with_the_typing(
        self, client, running, aud, sup, make_ticket
    ):
        first, second = make_ticket(), make_ticket(subject="Second")
        drawn = open_form(client, aud, "examined-add", running.pk)
        add(sup, running, "ticket", first.number)
        revision = fresh(running).revision
        response = client.post(
            url("examined-add", running.pk),
            {**drawn, "kind": "ticket", "number": second.number, "note": "Typed note KEEPME"},
        )
        assert response.status_code == 200
        body = main(response)
        assert escape(services.STALE) in body
        assert second.number in body and "Typed note KEEPME" in body
        assert fresh(running).revision == revision
        assert ExaminedRecord.objects.count() == 1


# --- 2. tickets on the page ---------------------------------------------------------------------


class TestTicketVisibility:
    @pytest.fixture
    def both(self, running, sup, make_ticket):
        ordinary = make_ticket(subject="Ordinary subject BETA")
        secret = make_ticket(restricted=True, subject=TICKET_SUBJECT)
        add(sup, running, "ticket", ordinary.number)
        add(sup, running, "ticket", secret.number)
        return ordinary, secret

    def test_the_page_shows_a_ticket_only_to_a_reader_who_may_open_it(
        self, client, running, both, sup, aud2
    ):
        ordinary, secret = both
        client.force_login(sup)
        page = text(client.get(url("detail", running.pk)))
        assert secret.number in page and TICKET_SUBJECT in page
        client.force_login(aud2)
        response = client.get(url("detail", running.pk))
        page = text(response)
        assert ordinary.number in page and "Ordinary subject BETA" in page
        assert secret.number not in page
        assert TICKET_SUBJECT not in page
        assert reverse("desk:request-detail", args=[secret.pk]) not in page

    def test_the_history_leaves_out_the_event_of_a_ticket_the_reader_cannot_open(
        self, client, running, both, sup, aud2
    ):
        ordinary, secret = both
        client.force_login(sup)
        theirs = history(client.get(url("detail", running.pk)))
        assert theirs.count("Added to what was examined") == 2
        assert secret.number in theirs
        client.force_login(aud2)
        mine = history(client.get(url("detail", running.pk)))
        assert mine.count("Added to what was examined") == 1
        assert ordinary.number in mine and secret.number not in mine

    def test_a_removal_event_is_left_out_the_same_way(self, client, running, sup, aud2, both):
        _ordinary, secret = both
        row = ExaminedRecord.objects.get(request=secret)
        go(services.remove_examined, sup, running, examined=row, reason="Wrong one.")
        client.force_login(aud2)
        assert "Removed from what was examined" not in history(
            client.get(url("detail", running.pk))
        )
        client.force_login(sup)
        assert "Removed from what was examined" in history(client.get(url("detail", running.pk)))

    def test_a_reader_who_cannot_open_the_ticket_cannot_open_its_remove_form(
        self, client, running, both, aud2, aud
    ):
        _ordinary, secret = both
        row = ExaminedRecord.objects.get(request=secret)
        address = url("examined-remove", running.pk, row.pk)
        for who in (aud, aud2):
            client.force_login(who)
            assert client.get(address).status_code == 404, who
            assert client.post(address, {"reason": "x"}).status_code == 404, who
        assert fresh(row).removed_at is None

    def test_the_report_page_lists_a_ticket_only_when_the_signer_may_open_it(
        self, client, make_audit, aud2, sup, make_ticket, allow_lead_signature
    ):
        secret = make_ticket(restricted=True, subject=TICKET_SUBJECT)
        ordinary = make_ticket(subject="Ordinary subject BETA")
        audit = make_audit(lead=aud2, auditors=[sup])
        for who in (aud2, sup):
            go(
                services.state_independence,
                who,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        audit = go(services.start, aud2, audit, reason="The audit team is ready to begin.")
        add(sup, audit, "ticket", secret.number)
        add(sup, audit, "ticket", ordinary.number)
        go(
            services.prepare_report,
            aud2,
            audit,
            summary="Review complete.",
            reason="The team has completed its review.",
        )
        client.force_login(aud2)
        response = client.get(url("report", audit.pk))
        assert response.status_code == 200
        numbers = [item["number"] for item in response.context["facts"]["examined"]]
        assert numbers == [ordinary.number]
        assert secret.number not in text(response)


# --- 3. modules off -----------------------------------------------------------------------------


class TestModulesOff:
    def test_numbers_without_links_and_no_remove_while_the_modules_are_off(
        self, client, running, aud, sup, make_document, make_ticket
    ):
        from nonconformance import services as nc_services

        nc = nc_services.raise_nonconformance(
            actor=sup, title="Jam", description="Two jams.", source="equipment", severity="minor"
        )
        document = make_document()
        ticket = make_ticket()
        quality = add(aud, running, "quality", nc.number)
        doc = add(aud, running, "document", document.number)
        tick = add(aud, running, "ticket", ticket.number)
        client.force_login(aud)
        on = text(client.get(url("detail", running.pk)))
        assert reverse("nonconformance:detail", args=[nc.pk]) in on
        assert reverse("documents:detail", args=[document.pk]) in on
        assert url("examined-remove", running.pk, quality.pk) in on
        LabModule.objects.filter(key__in=["nonconformance", "documents"]).update(is_enabled=False)
        response = client.get(url("detail", running.pk))
        assert response.status_code == 200
        off = text(response)
        assert nc.number in off and document.number in off
        assert reverse("nonconformance:detail", args=[nc.pk]) not in off
        assert reverse("documents:detail", args=[document.pk]) not in off
        assert url("examined-remove", running.pk, quality.pk) not in off
        assert url("examined-remove", running.pk, doc.pk) not in off
        assert url("examined-remove", running.pk, tick.pk) in off

    def test_the_add_form_offers_only_the_kinds_whose_module_is_on(
        self, client, running, aud, docs_on
    ):
        client.force_login(aud)
        kinds = lambda: [  # noqa: E731
            value
            for value, _label in client.get(url("examined-add", running.pk))
            .context["form"]
            .fields["kind"]
            .choices
        ]
        assert kinds() == ["ticket", "quality", "document"]
        LabModule.objects.filter(key="documents").update(is_enabled=False)
        assert kinds() == ["ticket", "quality"]
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        assert kinds() == ["ticket"]


# --- 4. removal ---------------------------------------------------------------------------------


class TestRemovalForm:
    @pytest.fixture
    def listed(self, running, aud, make_ticket):
        return add(aud, running, "ticket", make_ticket().number)

    def test_the_form_removes_with_a_reason(self, client, running, aud, listed):
        drawn = open_form(client, aud, "examined-remove", running.pk, listed.pk)
        missing = client.post(
            url("examined-remove", running.pk, listed.pk), {**drawn, "reason": ""}
        )
        assert missing.status_code == 200 and fresh(listed).removed_at is None
        response = client.post(
            url("examined-remove", running.pk, listed.pk), {**drawn, "reason": "Wrong ticket."}
        )
        assert response.status_code == 302
        assert fresh(listed).removal_reason == "Wrong ticket."
        page = main(client.get(url("detail", running.pk)))
        assert "Removed" in page and "Wrong ticket." in page

    def test_a_form_drawn_before_a_removal_says_so_and_keeps_the_reason(
        self, client, running, aud, sup, listed
    ):
        drawn = open_form(client, aud, "examined-remove", running.pk, listed.pk)
        go(services.remove_examined, sup, running, examined=listed, reason="Removed first.")
        response = client.post(
            url("examined-remove", running.pk, listed.pk),
            {**drawn, "reason": "My own typed reason KEEPME"},
        )
        assert response.status_code == 200
        body = main(response)
        assert escape(services.EXAMINED_GONE) in body
        assert "My own typed reason KEEPME" in body
        assert fresh(listed).removal_reason == "Removed first."

    def test_a_removed_row_is_still_named_by_its_form(self, client, running, aud, listed):
        go(services.remove_examined, aud, running, examined=listed, reason="Gone.")
        client.force_login(aud)
        response = client.get(url("examined-remove", running.pk, listed.pk))
        # Opened after the removal: not offered, back to the audit with the reason.
        assert response.status_code == 302
        assert response.url == reverse("internal_audits:detail", args=[running.pk])
        assert escape(services.EXAMINED_GONE) in client.get(response.url).content.decode()

    def test_a_remove_form_drawn_before_the_removal_says_so_and_keeps_the_reason(
        self, client, running, aud, listed
    ):
        drawn = fresh(running).revision
        go(services.remove_examined, aud, running, examined=listed, reason="Gone.")
        client.force_login(aud)
        response = client.post(
            url("examined-remove", running.pk, listed.pk),
            {"expected_revision": drawn, "reason": "Typed before it went."},
        )
        assert response.status_code == 200
        assert escape(services.EXAMINED_GONE) in main(response)
        assert "Typed before it went." in main(response)

    def test_a_form_of_another_audit_is_not_found(self, client, running, aud, listed, make_audit):
        other = make_audit()
        client.force_login(aud)
        assert client.get(url("examined-remove", other.pk, listed.pk)).status_code == 404


# --- 10. the link page --------------------------------------------------------------------------


class TestLinkPage:
    @pytest.fixture
    def examined_link(self, running, aud, lis):
        return go(
            services.link_examined_record,
            aud,
            running,
            **record_args(lis),
            reason="Cite the external evidence.",
        ).link

    def test_the_audit_is_listed_for_readers_with_a_role_while_the_module_is_on(
        self, client, running, examined_link, tech, agent, manager
    ):
        address = reverse("link_records:link-detail", args=[examined_link.pk])
        for who in (tech, agent, manager):
            client.force_login(who)
            response = client.get(address)
            assert response.status_code == 200
            assert running.number in text(response)
            assert url("detail", running.pk) in text(response)
            assert [row.audit for row in response.context["audits_examined"]] == [running]

    def test_the_audit_is_not_listed_when_the_module_is_off(
        self, client, running, examined_link, tech
    ):
        LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
        client.force_login(tech)
        response = client.get(reverse("link_records:link-detail", args=[examined_link.pk]))
        assert response.status_code == 200
        assert response.context["audits_examined"] == []
        assert running.number not in text(response)

    def test_a_link_nobody_examined_lists_no_audit(self, client, running, lis, tech, sup):
        link, _ = link_services.quality_reference(
            sup, system=lis, record_type="order", identifier="ORD-TEST-000999"
        )
        client.force_login(tech)
        response = client.get(reverse("link_records:link-detail", args=[link.pk]))
        assert response.context["audits_examined"] == []

    def test_a_removed_listing_is_still_shown(self, client, running, aud, examined_link, tech):
        row = ExaminedRecord.objects.get(link=examined_link)
        go(services.remove_examined, aud, running, examined=row, reason="Listed twice.")
        client.force_login(tech)
        response = client.get(reverse("link_records:link-detail", args=[examined_link.pk]))
        assert running.number in text(response)
