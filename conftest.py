"""Fixtures for every test suite run from the repository root (pyproject testpaths)."""

import pytest


@pytest.fixture(autouse=True)
def _confirmed_unless_marked(request, monkeypatch):
    """Tests that are not about Confirm it is you (accounts.confirmation) save as if the person had
    just confirmed it is them (accounts.confirmation.check, which current() and every form that asks
    read), so that every such form need not be filled in twice. A test marked `confirmation` gets
    the real check."""
    if request.node.get_closest_marker("confirmation") is None:
        monkeypatch.setattr("accounts.confirmation.check", lambda request: (True, None))


@pytest.fixture
def regional_network(db):
    """Three regional teams plus the original laboratory for all regions."""
    from django.contrib.auth.models import Group

    from accounts.models import User
    from locations.tests.examples import make_regional_network
    from teams.services import add_member

    admin = User.objects.create_user("regional_admin", "regions@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    network = make_regional_network(admin)
    add_member(actor=admin, team=network.teams["MAIN"], user=admin)
    return network
