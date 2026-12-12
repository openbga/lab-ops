"""A synthetic release with a script, a corrected result and two evidence files."""

import secrets

from django.contrib.auth.models import Group, Permission

from accounts.models import User
from accounts.roles import SOFTWARE_RELEASE_CAPABILITY
from attachments.inspection import inspect_bytes
from labeval import exceptions, release, testing

from .testing_setup import approved


def args(system, **extra):
    system.refresh_from_db()
    return dict(actor=system.owner, pk=system.pk, revision=system.revision) | extra


def released(actor):
    quality = User.objects.create_user(
        "history_quality", "history_quality@example.invalid", password=secrets.token_urlsafe(24)
    )
    quality.groups.add(Group.objects.get_or_create(name="technical")[0])
    quality.user_permissions.add(Permission.objects.get(codename=SOFTWARE_RELEASE_CAPABILITY))
    plan = approved(actor)
    system = plan.version.system

    def keys():
        return args(system, version_pk=plan.version_id)

    test = testing.add_test(
        **keys(),
        plan_pk=plan.pk,
        title="Weekly calendar",
        kind="scripted",
        requirements=list(plan.requirements.all()),
        steps="Choose a week",
        expected="Seven columns",
        reason="Test the complete calendar week.",
    )
    first = testing.record_run(
        **keys(),
        plan_pk=plan.pk,
        test_pk=test.pk,
        actual="Five columns",
        passed=False,
        reason="Record the first calendar layout check.",
        files=[inspect_bytes("private-name.txt", b"five")],
    )
    testing.record_run(
        **keys(),
        plan_pk=plan.pk,
        test_pk=test.pk,
        actual="Seven columns",
        passed=True,
        files=[inspect_bytes("private-name.txt", b"seven")],
        corrects=first,
        reason="Recorded the other calendar",
    )
    issue = exceptions.raise_exception(
        **keys(),
        happened="Preview clipped",
        effect="No change to printout",
        reason="Assess whether the preview affects the printed layout.",
    )
    exceptions.resolve_exception(
        **keys(), exception_pk=issue.pk, outcome="accepted", reason="Printing only"
    )
    decision = None
    for capacity, signer in (("owner", actor), ("quality", quality)):
        fields = (
            {"decision_pk": decision.pk}
            if decision
            else {"outcome": "approved", "reason": "All checks complete"}
        )
        decision = release.sign_release(
            **(keys() | {"actor": signer}),
            capacity=capacity,
            password_hash=signer.password,
            shown=release.signing_key(signer, system.candidate, decision),
            **fields,
        )
    system.refresh_from_db()
    return system
