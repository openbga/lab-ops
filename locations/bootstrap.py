"""Name the starter exactly once when a deployment first sets up its profile."""

from core.addresses import PostalAddress

from .models import INITIAL_LABORATORY_ID, STARTER, PerformingLaboratory


def initialize_laboratory(profile):
    """Called within setup_lab or the demonstration seed, after creating the profile."""
    lab = PerformingLaboratory.objects.select_for_update().filter(pk=INITIAL_LABORATORY_ID).first()
    if lab is None:
        # reset_demo truncated every table and restarted its sequence.
        lab = PerformingLaboratory(**STARTER)
    elif lab.revision != 1 or lab.name != STARTER["name"] or lab.code != STARTER["code"]:
        return None
    lab.name = profile.name
    for field in PostalAddress._meta.fields:
        setattr(lab, field.name, getattr(profile, field.name))
    lab.save()
    return lab
