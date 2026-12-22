from django.apps import AppConfig


class ImposeConfig(AppConfig):
    name = "apps.impose"
    verbose_name = "Templates"
    priority = 70
    divider_title = "Setup"

    def ready(self):
        from . import signals  # noqa: F401
