from django.urls import include, path

from . import views

app_name = "training"
urlpatterns = [
    path("", views.training_list, name="list"),
    path("declarations/", include("training.declarations.urls", namespace="declarations")),
    path("competency/", include("training.competence.urls", namespace="competence")),
    path("people/", views.people, name="people"),
    path("people/<int:person_id>/", views.person, name="person"),
    path(
        "people/<int:person_id>/personnel/",
        include("training.personnel.urls", namespace="personnel"),
    ),
    path("new/", views.create, name="create"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/correct/", views.correct, name="correct"),
    path("<int:pk>/review/", views.review, name="review"),
]
