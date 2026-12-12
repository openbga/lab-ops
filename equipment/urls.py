"""The register and all of its actions share the equipment switch."""

from django.urls import path

from core.modules import module_view

from . import views
from .nc_links import nc_urls

app_name = "equipment"
page = module_view(app_name)

urlpatterns = [
    path("", page(views.register), name="list"),
    path("new/", page(views.create), name="create"),
    path("<int:pk>/", page(views.detail), name="detail"),
    path("<int:pk>/edit/", page(views.edit), name="edit"),
    path("<int:pk>/retire/", page(views.retire), name="retire"),
    path("<int:pk>/events/new/", page(views.record), name="record"),
    path("<int:pk>/events/<int:event_pk>/correct/", page(views.correct), name="correct"),
    *nc_urls,
]
