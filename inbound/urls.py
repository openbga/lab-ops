from django.urls import path, re_path

from . import orders, quality, tickets, transport

app_name = "inbound"
urlpatterns = [
    path("capabilities/", transport.capabilities, name="capabilities"),
    *quality.urlpatterns,
    *tickets.urlpatterns,
    *orders.urlpatterns,
    re_path(r"^.*$", transport.missing),
]
