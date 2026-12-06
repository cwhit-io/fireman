from django.urls import path

from . import ask_ember, views

app_name = "core"

urlpatterns = [
    path("ask-ember/", ask_ember.conversation, name="ask_ember"),
    path("ask-ember/avatar/", ask_ember.avatar, name="ask_ember_avatar"),
    path("", views.index, name="index"),
    path("qr/", views.qr_page, name="qr_page"),
    path("qr/image/", views.qr_image, name="qr_image"),
    path("links/", views.links_page, name="links"),
    path("printer-setup/", views.printer_setup, name="printer_setup"),
    path(
        "downloads/printer-driver/<str:platform>/",
        views.printer_driver_download,
        name="printer_driver_download",
    ),
]
