"""Fixtures for opening privacy action dialogs in each authorized role."""

from django.urls import reverse


def privacy_surfaces() -> dict[str, dict[str, str]]:
    from django.utils import timezone

    from accounts.models import User
    from desk.models import Channel, EntryKind
    from privacy import selectors, services
    from privacy.models import CheckKind, RequestKind
    from request_forms.definition import read
    from request_forms.models import RequestTemplate
    from request_forms.services import create_request_with_form

    admin = User.objects.get(username="demo_admin")
    supervisor = User.objects.get(username="demo_supervisor")
    access = selectors.requests(supervisor).get(kind=RequestKind.ACCESS).ticket
    check = selectors.verifications(supervisor, access.pk).get()
    template = RequestTemplate.objects.get(key="privacy-access")

    def draft(subject):
        return create_request_with_form(
            actor=supervisor,
            template=template,
            expected_definition=read(template).token,
            values={},
            subject=subject,
            channel=Channel.PHONE,
            first_entry_kind=EntryKind.NOTE,
        )

    def register(ticket):
        period = selectors.periods(supervisor).get(kind=RequestKind.ACCESS)
        services.register_request(
            actor=supervisor,
            ticket_id=ticket.pk,
            expected_revision=ticket.revision,
            received_on=timezone.localdate(),
            period_revision=period.revision,
        )

    unregistered = draft("Example ready to register")
    open_record = draft("Example awaiting a decision")
    register(open_record)
    decided = draft("Example awaiting notification")
    register(decided)
    services.decide_request(
        actor=supervisor, ticket_id=decided.pk, expected_revision=1, decision="Copy prepared."
    )
    active = selectors.methods(admin, kind=CheckKind.IDENTITY).first()
    retired = services.add_method(
        actor=admin, kind=CheckKind.IDENTITY, name="Example retired method"
    )
    services.set_method_active(
        actor=admin,
        method_id=retired.pk,
        is_active=False,
        expected_revision=retired.revision,
        reason="Example method unavailable.",
    )

    def route(name, *args):
        return reverse(f"privacy:{name}", args=args)

    return {
        admin.username: {
            "privacy:period-edit": route("period-edit", RequestKind.ACCESS),
            "privacy:method-add": route("method-add"),
            "privacy:method-retire": route("method-retire", active.pk),
            "privacy:method-restore": route("method-restore", retired.pk),
        },
        supervisor.username: {
            "privacy:request-register": route("request-register", unregistered.pk),
            "privacy:request-extend": route("request-extend", open_record.pk),
            "privacy:request-decide": route("request-decide", open_record.pk),
            "privacy:request-notify": route("request-notify", decided.pk),
            "privacy:request-correct": route("request-correct", access.pk),
            "privacy:check-record": route("check-record", access.pk),
            "privacy:check-correct": route("check-correct", access.pk, check.pk),
        },
    }
