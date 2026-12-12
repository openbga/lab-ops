from django.urls import path

from . import views

app_name = "due"
urlpatterns = [
    path("", views.work, name="work"),
    path("reminders/", views.reminders, name="reminders"),
]
