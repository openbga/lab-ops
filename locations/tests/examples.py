"""Synthetic data for integration tests and local checks on a disposable single-lab database."""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction

from accounts.models import User
from accounts.roles import require_role
from locations.models import PerformingLaboratory, Region, locations_enabled
from locations.services import save_laboratory, save_region
from teams.models import Team, ensure_default_team
from teams.services import create_team


@dataclass
class RegionalNetwork:
    admin: User
    regions: dict[str, Region]
    laboratories: dict[str, PerformingLaboratory]
    teams: dict[str, Team]


@transaction.atomic
def make_regional_network(admin):
    """Add three regional teams and keep the original laboratory and default team as MAIN."""
    require_role(admin, "admin")
    if locations_enabled():
        raise ValidationError("Start with one laboratory and no regions.")
    main = ensure_default_team()
    network = RegionalNetwork(admin, {}, {"MAIN": main.laboratory}, {"MAIN": main})
    for code, name, countries, zone in (
        ("NORTH", "North", ["CA", "US"], "America/Toronto"),
        ("SOUTH", "South", ["AU", "NZ"], "Australia/Sydney"),
        ("CENTRAL", "Central", ["DE", "FR"], "Europe/Berlin"),
    ):
        region = save_region(actor=admin, name=name, countries=countries)
        lab = save_laboratory(
            actor=admin,
            name=f"{name} laboratory",
            code=code,
            all_regions=False,
            regions=[region],
            country=countries[0],
            timezone=zone,
        )
        team = create_team(actor=admin, name=f"{name} intake", laboratory=lab)
        network.regions[code] = region
        network.laboratories[code] = lab
        network.teams[code] = team
    return network
