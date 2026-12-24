"""Routing URLs — retired screens redirect so bookmarks do not 404."""

from django.urls import path
from django.views.generic.base import RedirectView

from . import fiery_console

app_name = "routing"

urlpatterns = [
    # Experimental Fiery console (Command WorkStation replacement)
    path("fiery-console/", fiery_console.fiery_console, name="fiery_console"),
    path(
        "fiery-console/status/",
        fiery_console.fiery_console_status,
        name="fiery_console_status",
    ),
    path(
        "fiery-console/jobs/",
        fiery_console.fiery_console_jobs,
        name="fiery_console_jobs",
    ),
    path(
        "fiery-console/job/<str:job_id>/action/",
        fiery_console.fiery_job_action,
        name="fiery_job_action",
    ),
    path(
        "fiery-console/job/<str:job_id>/delete/",
        fiery_console.fiery_job_delete,
        name="fiery_job_delete",
    ),
    path(
        "fiery-console/job/<str:job_id>/update/",
        fiery_console.fiery_job_update,
        name="fiery_job_update",
    ),
    path(
        "fiery-console/job/<str:job_id>/match-tray/",
        fiery_console.fiery_job_match_tray,
        name="fiery_job_match_tray",
    ),
    path(
        "fiery-console/job/<str:job_id>/reimpose/",
        fiery_console.fiery_job_reimpose,
        name="fiery_job_reimpose",
    ),
    # Retired screens redirect so bookmarks do not 404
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
