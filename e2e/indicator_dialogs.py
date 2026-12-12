"""Exercise a completed period on the fresh demonstration register."""

from django.urls import reverse


def indicator_surfaces() -> dict[str, dict[str, str]]:
    from desk.report_forms import month_key
    from nonconformance.indicator_models import Indicator, Measure

    indicator = Indicator.objects.get(measure=Measure.MANUAL)
    args = [indicator.pk, month_key(indicator.starts_on)]
    return {
        "demo_supervisor": {
            f"nonconformance:indicator-{action}": reverse(
                f"nonconformance:indicator-{action}", args=args[:count]
            )
            for action, count in (
                ("create", 0),
                ("edit", 1),
                ("retire", 1),
                ("value", 2),
                ("review", 2),
            )
        }
    }
