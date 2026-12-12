"""Neighbours of the first review round's fixes (files on a nonconformance): the record page is
drawn in one reading, so every panel agrees with its History whatever commits while it is drawn,
and the readers' controls follow the same reading. Synthetic data only."""

import pytest
from django.urls import reverse

from desk.tests.test_kept_typing import browser_for
from desk.tests.test_review_jobs_account_and_drawn_page import during_page
from nonconformance import services, views
from nonconformance.models import Status
from nonconformance.tests import test_files as candidate
from nonconformance.tests.test_files import add, fresh
from nonconformance.tests.test_files import withdraw as withdraw_file

owned = candidate.owned


def detail(nc):
    return reverse("nonconformance:detail", args=[nc.pk])


def titles(page, title):
    return [event for event in page.context["history"] if event["title"] == title]


@pytest.mark.django_db(transaction=True)
def test_a_file_added_while_the_page_is_drawn_is_in_neither_files_nor_history(owned, agent, lead):
    reader = browser_for(lead)

    def change():
        add(agent, owned, description="Late log")

    page = during_page(views, "_history", change, lambda: reader.get(detail(owned)))
    assert page.status_code == 200
    assert [item.description for item in page.context["files"]] == []
    assert titles(page, "File added") == []


@pytest.mark.django_db(transaction=True)
def test_an_action_added_while_the_page_is_drawn_agrees_with_history(owned, agent, lead):
    from datetime import timedelta

    from django.utils import timezone

    reader = browser_for(lead)

    def change():
        nc = fresh(owned)
        services.add_action(
            reason="Address the cause found in the review.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            description="Replace the print head.",
            assignee=agent,
            due_on=timezone.localdate() + timedelta(days=3),
        )

    page = during_page(views, "_history", change, lambda: reader.get(detail(owned)))
    assert len(page.context["actions"]) == len(titles(page, "Action added")) == 0


@pytest.mark.django_db(transaction=True)
def test_a_status_change_while_the_page_is_drawn_agrees_with_the_record(owned, agent, lead):
    reader = browser_for(lead)

    def change():
        nc = fresh(owned)
        services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            status=Status.INVESTIGATING,
        )

    page = during_page(views, "_history", change, lambda: reader.get(detail(owned)))
    assert page.context["nc"].status == Status.OPEN
    assert titles(page, "Status changed") == []


@pytest.mark.django_db(transaction=True)
def test_controls_follow_the_role_of_the_same_reading(owned, agent, lead):
    """A supervisor role removed while the page is drawn: the page shows the supervisor's
    controls of its reading and the history of that same reading."""
    from django.contrib.auth.models import Group

    [stored] = add(agent, owned)
    reader = browser_for(lead)

    def change():
        lead.groups.set([Group.objects.get_or_create(name="technical")[0]])

    page = during_page(views, "_history", change, lambda: reader.get(detail(owned)))
    withdraw_url = reverse("nonconformance:file-withdraw", args=[owned.pk, stored.pk])
    assert page.context["is_supervisor"] is True
    assert withdraw_url in page.content.decode()


@pytest.mark.django_db(transaction=True)
def test_a_withdrawal_after_the_page_is_drawn_shows_on_the_next_one(owned, agent, lead, lead2):
    [stored] = add(agent, owned)
    reader = browser_for(lead)
    first = reader.get(detail(owned))
    assert first.context["files"][0].withdrawn_at is None
    withdraw_file(lead2, stored)
    second = reader.get(detail(owned))
    assert second.context["files"][0].withdrawn_at is not None
    assert len(titles(second, "File withdrawn")) == 1
