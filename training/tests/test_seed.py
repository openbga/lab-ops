import pytest

from core.models import LabModule
from core.seeding import SeedContext
from training import seed
from training.models import Review, TrainingRecord


@pytest.mark.django_db
def test_training_demo_runs_once_and_respects_switch(make_user):
    for name, role in (
        ("admin", "admin"),
        ("supervisor", "supervisor"),
        ("technical", "technical"),
        ("client_services", "client_services"),
    ):
        make_user(f"demo_{name}", role)
    context = SeedContext(password="", fresh_demo=True)
    for _ in range(2):
        seed.seed_setup(context)
        seed.seed_records(context)
    assert TrainingRecord.objects.count() == 2
    assert Review.objects.count() == 1
    LabModule.objects.filter(key="training").update(is_enabled=False)
    seed.seed_setup(context)
    assert not LabModule.objects.get(key="training").is_enabled
