"""The provider posts to the stateless API. Staff use the authenticated lab pages."""

from django.urls import include, path

from . import urls, webhook

app_name = "ticket_mail"
urlpatterns = [
    path("api/v1/mail/receive/", webhook.receive, name="receive"),
    path("lab/ticket-email/", include(urls.urlpatterns)),
]
