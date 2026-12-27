from django.urls import path

from core.modules import module_view

from . import views

app_name = "inventory"
page = module_view(app_name)

urlpatterns = [
    path("", page(views.register), name="list"),
    path("new/", page(views.create), name="create"),
    path("items/<int:pk>/", page(views.item_detail), name="item"),
    path("items/<int:pk>/edit/", page(views.edit_item), name="edit-item"),
    path("items/<int:pk>/receive/", page(views.receive_lot), name="receive-lot"),
    path("lots/<int:pk>/", page(views.lot_detail), name="lot"),
    path("lots/<int:pk>/edit/", page(views.edit_lot), name="edit-lot"),
    path("lots/<int:pk>/receive/", page(views.movement), name="receive"),
    path("lots/<int:pk>/issue/", page(views.movement), name="issue"),
    path("lots/<int:pk>/recount/", page(views.movement), name="recount"),
]
