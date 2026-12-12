from django.urls import path

from . import views

app_name = "problem_reasons"
urlpatterns = [
    path("", views.reason_list, name="list"),
    path("new/", views.reason_form, name="create"),
    path("<int:pk>/", views.reason_detail, name="detail"),
    path("<int:pk>/edit/", views.reason_form, name="edit"),
    path("<int:pk>/retire/", views.reason_form, {"retire": True}, name="retire"),
]
