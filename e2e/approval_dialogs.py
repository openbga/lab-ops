"""Approval and task dialogs from the demonstration and additional synthetic tickets."""

from django.urls import reverse


def approval_surfaces() -> dict[str, dict[str, str]]:
    from accounts.models import User
    from approvals import client_workflow, workflow
    from approvals.models import Attempt, Outcome, State
    from clients.models import Client
    from desk.models import Channel, EntryKind
    from desk.services import create_request
    from request_forms import definition
    from request_forms.models import RequestTemplate
    from request_forms.services import create_request_with_form
    from taxonomy.models import RequestCategory
    from ticket_tasks.services import save_recipe

    admin = User.objects.get(username="demo_admin")
    technician = User.objects.get(username="demo_technical")
    template = RequestTemplate.objects.get(key="example-training-account-change")
    step = template.approval_steps.get(key="review-training-access")
    waiting = Attempt.objects.get(slot__step=step, current__state=State.WAITING)
    task = waiting.ticket.tasks.get(outcome="")

    # Keep the seeded decision open for Decide and Withdraw. Ask again needs a
    # different ticket whose most recent request already has a human decision.
    ticket = create_request_with_form(
        actor=admin,
        template=template,
        expected_definition=definition.read(template).token,
        values={},
        subject="Review a second training account",
        channel=Channel.PHONE,
        first_entry_kind=EntryKind.NOTE,
    )
    previous = ticket.approval_attempts.get(current__state=State.WAITING)
    workflow.decide(
        actor=technician,
        ticket=ticket,
        attempt_id=previous.pk,
        expected_revision=ticket.revision,
        outcome=Outcome.APPROVED,
    )
    recipe = save_recipe(
        actor=admin,
        template_id=template.pk,
        expected_revision=template.revision,
        key="check-training-contact",
        title="Confirm the training contact",
    )
    clinic_wait = Attempt.objects.get(slot__client_approval=True, current__state=State.WAITING)
    hospital_ticket = create_request(
        actor=admin,
        category=RequestCategory.objects.get(key="report-delivery"),
        client=Client.objects.get(account_number="EXGEN"),
        subject="Change the Example General Hospital delivery address",
        first_entry_body="The hospital would like future reports sent to its outpatient office.",
        channel=Channel.PHONE,
        first_entry_kind=EntryKind.NOTE,
    )
    hospital_ticket = client_workflow.request_change(
        actor=admin,
        ticket=hospital_ticket,
        expected_revision=hospital_ticket.revision,
        name="Report delivery address",
        instructions="Confirm the outpatient office as the new delivery address.",
    )
    external_wait = hospital_ticket.approval_attempts.get(current__state=State.WAITING)
    return {
        admin.username: {
            "client_approvals:request-change": reverse(
                "client_approvals:request-change", args=[clinic_wait.ticket_id]
            ),
            "client_approvals:record-external": reverse(
                "client_approvals:record-external", args=[external_wait.pk]
            ),
            "approvals:setup-add": reverse("approvals:setup-add", args=[template.pk]),
            "approvals:setup-edit": reverse("approvals:setup-edit", args=[step.pk]),
            "approvals:withdraw": reverse("approvals:withdraw", args=[waiting.pk]),
            "approvals:ask-again": reverse("approvals:ask-again", args=[previous.pk]),
            "ticket_tasks:add": reverse("ticket_tasks:add", args=[waiting.ticket_id]),
            "ticket_tasks:recipe-add": reverse("ticket_tasks:recipe-add", args=[template.pk]),
            "ticket_tasks:recipe-edit": reverse("ticket_tasks:recipe-edit", args=[recipe.pk]),
        },
        "demo_client": {
            "client_approvals:decide": reverse("client_approvals:decide", args=[clinic_wait.pk]),
        },
        technician.username: {
            "approvals:decide": reverse("approvals:decide", args=[waiting.pk]),
            "ticket_tasks:finish": reverse("ticket_tasks:finish", args=[task.ticket_id, task.pk]),
        },
    }
