from django.urls import path

from . import views

app_name = "ticket_tags"
urlpatterns = [
    path("", views.tag_list, name="list"),
    path("new/", views.tag_form, name="create"),
    path("<int:pk>/", views.tag_detail, name="detail"),
    path("<int:pk>/edit/", views.tag_form, name="edit"),
    path("<int:pk>/retire/", views.tag_form, {"retire": True}, name="retire"),
]
