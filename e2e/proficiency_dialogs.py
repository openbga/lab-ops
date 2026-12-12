"""Use independent example records to reach each stage without evaluating the demo event."""

from django.urls import reverse


def proficiency_surfaces() -> dict[str, dict[str, str]]:
    from accounts.models import User
    from nonconformance import proficiency, proficiency_signing
    from nonconformance.models import ProficiencyEvent

    admin = User.objects.get(username="demo_admin")
    pending = ProficiencyEvent.objects.select_related("analyst", "director").get(reference="SPR-01")
    analyst, director = pending.analyst, pending.director

    def attested(reference):
        event = proficiency.create_event(
            actor=admin,
            program=pending.program,
            reference=reference,
            due_on=pending.due_on,
            analyst=analyst,
            director=director,
        )
        return proficiency_signing.sign_analyst(
            actor=analyst,
            event=event,
            expected_revision=event.revision,
            shown_digest=proficiency_signing.preview(event, analyst)["digest"],
            proof=None,
            reason="Checked the example event.",
        )

    waiting = attested("SPR-02")
    ready = attested("SPR-03")
    ready = proficiency_signing.sign_director(
        actor=director,
        event=ready,
        expected_revision=ready.revision,
        shown_digest=proficiency_signing.preview(ready, director)["digest"],
        proof=None,
        reason="Reviewed the example attestation.",
    )

    def url(action, event=None):
        name = f"nonconformance:proficiency-{action}"
        return name, reverse(name, args=[event.pk] if event else ())

    return {
        admin.username: dict([url("create"), url("edit", pending), url("evaluate", ready)]),
        analyst.username: dict([url("analyst", pending)]),
        director.username: dict([url("director", waiting)]),
    }
