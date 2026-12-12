from django.urls import path

from core.modules import module_view

from . import disclosure_views as views

private = module_view("privacy")
urlpatterns = [
    path("", private(views.disclosures), name="disclosures"),
    path("<int:ticket_id>/", private(views.ticket), name="disclosure-ticket"),
    path("<int:ticket_id>/record/", private(views.record), name="disclosure-add"),
    path("correct/<int:pk>/", private(views.record), name="disclosure-correct"),
    path("<int:ticket_id>/accounting/", private(views.accounting), name="disclosure-accounting"),
]
