from django.urls import path

from core.modules import module_view

from . import views

app_name = "changes"
documents = module_view("documents")
record = "<int:pk>/"

urlpatterns = [
    path("", documents(views.register), name="list"),
    path("new/", documents(views.draft), name="create"),
    path(
        "from-action/<int:capa_id>/<int:action_id>/",
        documents(module_view("nonconformance")(views.draft)),
        name="from-action",
    ),
    path(record, documents(views.detail), name="detail"),
    path(record + "edit/", documents(views.draft), name="edit"),
    path(record + "approve/", documents(views.approve), name="approve"),
    path(record + "close/", documents(views.close), name="close"),
    path(record + "withdraw/", documents(views.withdraw), name="withdraw"),
]
