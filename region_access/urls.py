from django.urls import path

from . import views

app_name = "region_access"
urlpatterns = [
    path("", views.overview, name="overview"),
    path("setting/", views.policy_edit, name="policy-edit"),
    path("grants/add/", views.grant_add, name="grant-add"),
    path("grants/<int:pk>/edit/", views.grant_edit, name="grant-edit"),
    path("grants/<int:pk>/remove/", views.grant_edit, {"remove": True}, name="grant-remove"),
]
