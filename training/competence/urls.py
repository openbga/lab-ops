from django.urls import path

from . import views

app_name = "competence"
urlpatterns = [
    path("", views.register, name="list"),
    path("assessments/new/", views.entry_form, {"name": "record"}, name="record"),
    path("assessments/<int:pk>/", views.assessment, name="assessment"),
    path("assessments/<int:pk>/reassess/", views.entry_form, {"name": "reassess"}, name="reassess"),
    path("assessments/<int:pk>/correct/", views.entry_form, {"name": "correct"}, name="correct"),
    path("assessments/<int:pk>/void/", views.entry_form, {"name": "void"}, name="void"),
    path("authorizations/new/", views.entry_form, {"name": "grant"}, name="grant"),
    path("authorizations/<int:pk>/", views.authorization, name="authorization"),
    path("authorizations/<int:pk>/regrant/", views.entry_form, {"name": "regrant"}, name="regrant"),
    path(
        "authorizations/<int:pk>/withdraw/", views.entry_form, {"name": "withdraw"}, name="withdraw"
    ),
]
