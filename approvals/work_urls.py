from django.urls import path

from . import work_views

urlpatterns = [
    path("to-decide/", work_views.todo, name="todo"),
    path("<int:pk>/decide/", work_views.action, {"action": "decide"}, name="decide"),
    path("<int:pk>/withdraw/", work_views.action, {"action": "withdraw"}, name="withdraw"),
    path("<int:pk>/ask-again/", work_views.action, {"action": "ask-again"}, name="ask-again"),
]
