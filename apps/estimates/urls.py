from django.urls import path

from . import views

app_name = "estimates"

urlpatterns = [
    path("", views.estimate_list, name="list"),
    path("new/", views.estimate_new, name="new"),
    path("<int:pk>/", views.estimate_edit, name="edit"),
    path("<int:pk>/delete/", views.estimate_delete, name="delete"),
]
