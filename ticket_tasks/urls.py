from django.urls import path

from . import views

app_name = "ticket_tasks"
urlpatterns = [
    path("", views.queue, name="mine"),
    path("team/<int:pk>/", views.queue, name="team"),
    path("ticket/<int:pk>/add/", views.task_form, name="add"),
    path("ticket/<int:pk>/<int:task_id>/finish/", views.task_form, name="finish"),
    path("form/<int:pk>/add/", views.recipe_form, name="recipe-add"),
    path("recipe/<int:pk>/edit/", views.recipe_form, {"edit": True}, name="recipe-edit"),
]
