from django.apps import AppConfig


class MailMergeConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.mailmerge"
    verbose_name = "Mail Merge"
    priority = 90
