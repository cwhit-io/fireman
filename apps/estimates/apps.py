from django.apps import AppConfig


class EstimatesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.estimates"
    verbose_name = "Estimates"
    priority = 80
