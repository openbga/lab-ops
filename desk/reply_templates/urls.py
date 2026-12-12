from django.urls import path

from . import views

app_name = "reply_templates"

urlpatterns = [
    path("", views.template_list, name="list"),
    path("new/", views.template_form, name="create"),
    path("<int:pk>/", views.template_detail, name="detail"),
    path("<int:pk>/edit/", views.template_form, name="edit"),
    path("<int:pk>/retire/", views.template_retire, name="retire"),
]
