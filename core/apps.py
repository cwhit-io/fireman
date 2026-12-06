from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "People"
    priority = 20
    divider_title = "People"

    def ready(self):
        import core.checks  # noqa: F401 — registers system checks
