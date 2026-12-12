from django.urls import path

from . import views

app_name = "locations"
urlpatterns = [
    path("", views.overview, name="overview"),
    path("certificates/", views.certificates, name="certificates"),
    path("regions/new/", views.region_form, name="region-create"),
    path("regions/<int:pk>/edit/", views.region_form, name="region-edit"),
    path("laboratories/new/", views.laboratory_form, name="laboratory-create"),
    path("laboratories/<int:pk>/edit/", views.laboratory_form, name="laboratory-edit"),
]
