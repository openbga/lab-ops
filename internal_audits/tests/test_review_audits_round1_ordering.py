"""Authorized checklist edits and subsequent staff-account changes commit in order."""

import pytest
from django.core.exceptions import PermissionDenied
from django.db import transaction

from accounts.roles import require_staff
from core.models import AuditEvent
from desk.tests.test_review_assignment_lock_order_verify3 import Session, _blocked_by
from internal_audits import services
from internal_audits.models import Audit
from internal_audits.tests.conftest import fresh

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("change", ["remove-role", "end-grant", "deactivate"])
def test_staff_change_waits_for_authorized_checklist_edit(make_audit, aud, admin, change):
    audit = make_audit(auditors=[aud])

    def edit():
        return services.add_questions(
            actor=fresh(aud),
            audit=audit,
            expected_revision=audit.revision,
            questions="Did the two operators initial the record?",
            reason="Cover the planned checks.",
        )

    def update_staff():
        account = fresh(aud)
        if change == "remove-role":
            account.groups.remove(account.groups.get(name="technical"))
        elif change == "end-grant":
            account.user_permissions.remove(
                account.user_permissions.get(codename=services.AUDIT_CAPABILITY)
            )
        else:
            account.is_active = False
            account.changed_by = admin
            account.save()

    with transaction.atomic():
        Audit.objects.select_for_update().get(pk=audit.pk)
        editing = Session(edit).start()
        assert editing.waiting_or_ended() == "waiting", editing.error
        managing = Session(update_staff).start()
        state = managing.waiting_or_ended()
        waits_for_edit = state == "waiting" and _blocked_by(managing.pid, editing.pid)

    edit_result, staff_result = editing.join(), managing.join()
    assert waits_for_edit, "The account-management transaction should wait for the audit editor"
    assert edit_result == staff_result == "done", (editing.error, managing.error)
    assert audit.questions.get().added_by_id == aud.pk
    assert AuditEvent.objects.get(action="internal_audit.questions_added").actor_id == aud.pk
    after = fresh(aud)
    if change == "end-grant":
        assert not services.can_conduct(after)
    else:
        with pytest.raises(PermissionDenied):
            require_staff(after)
