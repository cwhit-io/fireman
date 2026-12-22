from django.apps import AppConfig


class JobsConfig(AppConfig):
    name = "apps.jobs"
    verbose_name = "Print jobs"
    priority = 100
    divider_title = "Shop"

    def ready(self):
        from .signals import cleanup  # noqa: F401
