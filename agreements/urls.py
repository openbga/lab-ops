"""The supplier register and shared agreement pages."""

from django.urls import path

from core.modules import module_view

from . import views
from .agreement_views import agreement_urls

app_name = "agreements"
page = module_view(app_name)

urlpatterns = [
    path("", page(views.supplier_list), name="list"),
    path("new/", page(views.create), name="create"),
    path("suppliers/<int:pk>/", page(views.supplier), name="supplier"),
    path("suppliers/<int:pk>/edit/", page(views.edit), name="edit"),
    path("suppliers/<int:pk>/retire/", page(views.retire), name="retire"),
    *agreement_urls,
]
