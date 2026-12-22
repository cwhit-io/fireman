"""Template helpers for Ember admin labels, groups, and breadcrumbs."""

from django import template

from core.admin_site import app_label_display, model_group, model_label

register = template.Library()


@register.simple_tag
def admin_model_label(app_label, object_name, fallback=""):
    return model_label(app_label, object_name, fallback)


@register.simple_tag
def admin_group_label(app_label, object_name):
    return model_group(app_label, object_name)


@register.simple_tag
def admin_app_label(app_label, fallback=""):
    return app_label_display(app_label, fallback)
