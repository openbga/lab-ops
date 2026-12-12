"""Keep an ordered pass on one published set of rules and table versions."""

from django.db import connection

from locations.models import hold_locations

RULES_LOCK = (19571, 0)


def hold_rules(*, writing=False, nowait=False):
    """Hold until this save commits. Editors take the exclusive form after the actor.

    A publisher locks only the rule or table records it writes. It never waits for
    a ticket, team or category lock under this lock. Intake and ticket changes can
    therefore hold their own records before they take the read side. With nowait, return
    whether the rules lock was acquired without waiting.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Read or publish ticket rules inside a transaction.")
    # Always take the locations gate first. A publication may name a region, and a
    # ticket pass may change its team. Taking this only on a match would reverse
    # the order of a placement edit and a running desk or timer event.
    hold_locations()
    lock = "pg_try_advisory_xact_lock" if nowait else "pg_advisory_xact_lock"
    if not writing:
        lock += "_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {lock}(%s, %s)", RULES_LOCK)
        return cursor.fetchone()[0] if nowait else True
