"""The starter on a populated deployment takes only the profile's identity and address."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_upgrade_copies_profile_once_and_keeps_inactive_teams():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate([("locations", None)]).apps
        profile = old.get_model("core", "Lab").objects.create(
            name="Original laboratory",
            address_line1="10 Example Way",
            city="Lake City",
            record_retention_statement="Synthetic profile statement",
        )
        old.get_model("teams", "Team").objects.create(
            slug="legacy", name="Earlier team", is_active=False
        )
        upgraded = MigrationExecutor(connection).migrate([("teams", "0004_team_laboratory")]).apps
        lab = upgraded.get_model("locations", "PerformingLaboratory").objects.get()
        assert lab.pk == 1 and lab.name == profile.name and lab.all_regions
        assert lab.address_line1 == profile.address_line1 and lab.city == profile.city
        assert lab.country == ""
        assert not upgraded.get_model("locations", "Region").objects.exists()
        teams = upgraded.get_model("teams", "Team").objects
        assert teams.get(slug="legacy").laboratory_id == lab.pk
        assert not teams.exclude(laboratory_id=lab.pk).exists()
        assert upgraded.get_model("core", "Lab").objects.get().record_retention_statement == (
            "Synthetic profile statement"
        )
    finally:
        MigrationExecutor(connection).migrate(latest)
