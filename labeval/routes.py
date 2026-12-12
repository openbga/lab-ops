from django.urls import path as django_path

from core.modules import module_view

from .common import MODULE

SYSTEM = "<int:pk>/"
VERSION = SYSTEM + "versions/<int:version_pk>/"


def path(route, view, name):
    return django_path(route, module_view(MODULE)(view), name=name)
