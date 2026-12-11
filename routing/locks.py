"""Keep an ordered pass on one published set of rules and table versions."""

from django.db import connection

RULES_LOCK = (19571, 0)


def hold_rules(*, writing=False):
    """Hold until this save commits. Editors take the exclusive form after the actor.

    A publisher locks only the rule or table records it writes. It never waits for
    a ticket, team or category lock under this lock. Intake and ticket changes can
    therefore hold their own records before they take the read side.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Read or publish ticket rules inside a transaction.")
    lock = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {lock}(%s, %s)", RULES_LOCK)
