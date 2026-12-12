from django.urls import path

from . import views

app_name = "continuity"
urlpatterns = [
    path("", views.disruption_list, name="list"),
    path("new/", views.disruption_form, name="create"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/edit/", views.disruption_form, name="edit"),
    path("exercises/", views.exercises, name="exercises"),
    path("exercises/new/", views.exercise_form, name="exercise-create"),
    path("exercises/<int:pk>/", views.exercise, name="exercise"),
    path("exercises/<int:pk>/edit/", views.exercise_form, name="exercise-edit"),
]
