"""The nonconformance API accepts a typed reference only to the calling system."""

from django.conf import settings
from django.urls import path, reverse

from nonconformance import inbound as quality

from .models import Scope
from .transport import Result, endpoint, fields, string


def _reference(data, *, opening=False):
    fields(
        data,
        required=("record_type", "identifier"),
        optional=("url", "identifier_scheme", "display_label"),
    )
    return {
        "record_type": string(data, "record_type", 20),
        "identifier": string(data, "identifier", 200),
        "identifier_scheme": string(data, "identifier_scheme", 40, required=False),
        "display_label": string(data, "display_label", 120, required=False),
        "url": string(data, "url", 500, required=opening),
    }


def _summary(call, nc):
    path = reverse("nonconformance:detail", args=[nc.pk], urlconf=settings.ROOT_URLCONF)
    origin = settings.PUBLIC_URL.rstrip("/")
    url = origin + path if origin.startswith("https://") else call.request.build_absolute_uri(path)
    return {"number": nc.number, "status": nc.status, "url": url}


@endpoint("nc.open", Scope.NC_OPEN, method="POST", mutation=True)
def open_nc(call, data):
    fields(
        data,
        required=("title", "description", "source", "severity", "area", "raised_by", "reference"),
    )
    nc = quality.open_record(
        call,
        title=string(data, "title", 160),
        description=string(data, "description", 4000),
        source=string(data, "source", 30),
        severity=string(data, "severity", 20),
        area=string(data, "area", 80),
        raised_by=string(data, "raised_by", 120),
        reference=_reference(data["reference"], opening=True),
    )
    if call.replay:
        return None
    return Result(_summary(call, nc), status=201, nc_ids=[nc.pk])


@endpoint("nc.read", Scope.NC_READ)
def read_nc(call, data, number):
    fields(data)
    nc, progress = quality.read_record(call, number)
    return Result({**_summary(call, nc), **progress}, nc_ids=[nc.pk])


@endpoint("nc.link", Scope.NC_LINK, method="POST", mutation=True)
def link_nc(call, data, number):
    nc = quality.link_record(call, number, _reference(data))
    if call.replay:
        return None
    return Result({"number": nc.number}, status=201, nc_ids=[nc.pk])


urlpatterns = [
    path("nonconformances/", open_nc, name="nc-open"),
    path("nonconformances/<str:number>/", read_nc, name="nc-read"),
    path("nonconformances/<str:number>/references/", link_nc, name="nc-link"),
]
