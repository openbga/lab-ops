from django.urls import path

from . import connection_views, consent, discovery, policy_views, transport

app_name = "assistants"

urlpatterns = [
    path("mcp", transport.mcp, name="mcp"),
    path("oauth/authorize", consent.authorize, name="authorize"),
    path("oauth/token", discovery.token, name="token"),
    path(".well-known/oauth-protected-resource/mcp", discovery.protected, name="protected"),
    path(
        ".well-known/oauth-authorization-server",
        discovery.authorization_server,
        name="authorization-server",
    ),
    path("lab/assistants/", policy_views.settings_page, name="settings"),
    path("lab/assistants/edit/", policy_views.edit, name="edit"),
    path("lab/assistants/clients/new/", policy_views.client_edit, name="client-add"),
    path("lab/assistants/clients/<int:pk>/edit/", policy_views.client_edit, name="client-edit"),
    path("lab/assistants/connections/", connection_views.all_connections, name="all-connections"),
    path("lab/assistants/connections/<int:pk>/end/", connection_views.end_connection, name="end"),
    path("account/assistants/", connection_views.connections, name="connections"),
    path("account/assistants/<int:pk>/end/", connection_views.disconnect, name="disconnect"),
]
