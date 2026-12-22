"""Routing URLs — retired screens redirect so bookmarks do not 404."""

from django.urls import path
from django.views.generic.base import RedirectView

app_name = "routing"

urlpatterns = [
    path("", RedirectView.as_view(url="/", permanent=False), name="list"),
    path("new/", RedirectView.as_view(url="/", permanent=False), name="create"),
    path("<int:pk>/edit/", RedirectView.as_view(url="/", permanent=False), name="edit"),
    path(
        "<int:pk>/delete/",
        RedirectView.as_view(url="/", permanent=False),
        name="delete",
    ),
    path(
        "<int:pk>/test-connection/",
        RedirectView.as_view(url="/", permanent=False),
        name="test_connection",
    ),
    path(
        "<int:pk>/duplicate/",
        RedirectView.as_view(url="/", permanent=False),
        name="duplicate",
    ),
]
