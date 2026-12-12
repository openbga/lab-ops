"""Current staff visibility for retained inbound calls and their change events."""

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import CharField, Exists, F, Lookup, OuterRef, Q
from django.db.models.functions import Cast

from core.modules import is_enabled
from inbound.models import Activity
from nonconformance.models import Nonconformance


class IsTarget(Lookup):
    """Match a record's PK to a call's bounded target array, using the PK index."""

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} = ANY({rhs})", (*lhs_params, *rhs_params)


def matching_targets(records, field):
    return records.order_by().filter(IsTarget(F("pk"), OuterRef(field)))


def visible_calls(tickets):
    # A batch or list can name several tickets. Keep the row only if every recorded
    # target remains in the reviewer's scope, including on an older export URL.
    allowed_tickets = ArraySubquery(matching_targets(tickets, "ticket_ids").values("pk"))
    records = Activity.objects.filter(ticket_ids__contained_by=allowed_tickets)
    if not is_enabled("nonconformance"):
        return records.filter(nc_ids=[]).exclude(scope__startswith="nc.")
    # Every staff role can read nonconformances while the module is on.
    allowed_ncs = ArraySubquery(
        matching_targets(Nonconformance.objects.all(), "nc_ids").values("pk")
    )
    return records.filter(nc_ids__contained_by=allowed_ncs)


def visible_changes(changes, calls):
    # The API event refers directly to the recorded call. Ordinary domain events
    # from the same transaction use the same server-generated request ID and actor.
    activity = Activity._meta.label_lower
    same_call = calls.filter(
        outcome=Activity.Outcome.CHANGED,
        request_ref=OuterRef("request_ref"),
        token__connection__account_id=OuterRef("actor_id"),
    )
    named_call = same_call.alias(text_id=Cast("pk", output_field=CharField())).filter(
        text_id=OuterRef("object_id")
    )
    return changes.filter(
        ~Q(object_type=activity) | Exists(named_call),
        Q(object_type=activity)
        | Q(actor__is_machine=False)
        | Exists(same_call.exclude(request_ref="")),
    )
