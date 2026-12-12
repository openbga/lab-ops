from django.urls import path

from . import setup_views

urlpatterns = [
    path("forms/<int:pk>/add/", setup_views.step_add, name="setup-add"),
    path("steps/<int:pk>/edit/", setup_views.step_edit, name="setup-edit"),
    path("forms/<int:pk>/try/", setup_views.trial, name="setup-trial"),
]
