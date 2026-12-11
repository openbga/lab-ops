"""The account that signs ticket changes by rules, regardless of what started the rule."""

from jobs.actor import free_identity, get_system_account
from jobs.models import JobSettings

USERNAME = "automation-rules"


def system_account(nowait=False):
    return get_system_account(
        field="rule_account",
        name="Automation rules",
        identity=lambda: free_identity(USERNAME),
        action="routing.system_account_created",
        reason="Created for ticket rules. Nobody signs in as this account.",
        nowait=nowait,
    )


def system_account_id():
    return JobSettings.objects.filter(pk=1).values_list("rule_account_id", flat=True).first()


def is_rule_account(user):
    return getattr(user, "pk", None) is not None and user.pk == system_account_id()
