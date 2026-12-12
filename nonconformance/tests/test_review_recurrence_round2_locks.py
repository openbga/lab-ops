"""Transactions already working on related records when a transfer or correction arrives."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from jobs.models import Notice
from nonconformance import capa_services, recurrence, services
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import (
    AREA,
    correct,
    decide,
    fresh,
    link,
    marks_of,
    raise_nc,
    reopen,
    watched,
)
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db(transaction=True)


def transfer(world, revision):
    return capa_services.set_owner(
        reason="Assign someone to investigate.",
        actor=world.lead2,
        capa=world.capa,
        expected_revision=revision,
        owner=world.helper,
    )


# Adopted in round 2. Documented limit (docs/architecture.md, recurrence watch): the release before
# 0010, still serving during an upgrade, takes no watches' lock, so a reopening or an owner change
# it makes at the same moment as a raise or correction on this release is not ordered against it.
UPGRADE_WINDOW = (
    "Documented limit: a change made at the same moment by the release before 0010, serving during "
    "an upgrade, takes no watches' lock"
)


@pytest.mark.parametrize(
    "previous_release",
    [
        pytest.param(
            True,
            id="previous-release",
            marks=pytest.mark.xfail(strict=True, reason=UPGRADE_WINDOW),
        ),
        pytest.param(False, id="candidate"),
    ],
)
def test_owner_at_correction_commit_receives_the_notice(ctx, previous_release):
    watched(ctx)
    nc = raise_nc(ctx.tech, area="Unmatched at raising")
    reopened = reopen(ctx)

    def change_owner():
        if previous_release:
            # 4225238 set_owner did the same row checks and save, without 9a5e4bd's advisory lock.
            with patch.object(recurrence, "hold_watches"):
                return transfer(ctx, reopened.revision)
        return transfer(ctx, reopened.revision)

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            correct(ctx, nc, area=AREA)
            pid, later = submit(pool, change_owner)
            wait_until_finished_or_blocked(pid, later)
            owner_at_commit = fresh(ctx.capa).owner_id
        later.result(timeout=15)
    [mark] = marks_of(nc)
    notice = Notice.objects.get(topic=recurrence.TOPIC, object_id=mark.pk)
    assert notice.recipient_id == owner_at_commit


def run_neighbor(world, operation, nc, mark, removal):
    if operation == "close":
        return capa.close(world)
    if operation == "reopen":
        return reopen(world)
    if operation == "link":
        return link(world, nc)
    if operation == "unlink":
        return capa_services.unlink_nonconformance(
            actor=world.lead,
            capa=world.capa,
            expected_revision=capa.rev(world),
            link=removal,
            reason="Correcting a synthetic link.",
        )
    if operation == "edit-plan":
        return capa.add(world)
    if operation == "decide":
        return decide(world, mark=mark)
    notice = Notice.objects.get(topic=recurrence.TOPIC, object_id=mark.pk)
    assert recurrence.prepare_recurrence_notice(notice) is not None


@pytest.mark.parametrize(
    "operation", ["close", "reopen", "link", "unlink", "edit-plan", "decide", "notice"]
)
@pytest.mark.parametrize("saving", ["transfer", "correct"])
def test_related_work_and_new_lock_takers_complete_or_refuse_the_stale_form(ctx, operation, saving):
    watched(ctx)
    nc = raise_nc(ctx.tech)
    [mark] = marks_of(nc)
    if operation != "reopen":
        reopen(ctx)
    if operation == "close":
        capa.status(ctx, "effectiveness_check")
        capa.check(ctx)
    removal = link(ctx, nc) if operation == "unlink" else None
    target = fresh(ctx.capa if saving == "transfer" else nc)
    drawn = target.revision

    def save():
        try:
            if saving == "transfer":
                transfer(ctx, drawn)
            else:
                services.update_details(
                    actor=ctx.lead2,
                    nc=nc,
                    expected_revision=drawn,
                    area=nc.area,
                    source=nc.source,
                    severity=nc.severity,
                    title="Reviewed title",
                    description=nc.description,
                    reason="Synthetic correction.",
                )
            return "saved"
        except ValidationError as exc:
            return exc.messages

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            run_neighbor(ctx, operation, nc, mark, removal)
            revision_after_neighbor = fresh(target).revision
            pid, later = submit(pool, save)
            wait_until_finished_or_blocked(pid, later)
        outcome = later.result(timeout=15)
    if drawn != revision_after_neighbor:
        assert outcome == [capa_services.STALE if saving == "transfer" else services.STALE]
    else:
        assert outcome == "saved"
        updated = fresh(target)
        assert (
            updated.owner_id == ctx.helper.pk
            if saving == "transfer"
            else updated.title == "Reviewed title"
        )
