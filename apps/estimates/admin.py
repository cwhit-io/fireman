from django.contrib import admin

from .models import Estimate


@admin.register(Estimate)
class EstimateAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "total",
        "ministry",
        "gl_number",
        "paper_unknown",
        "updated_at",
    )
    list_filter = ("paper_unknown",)
    search_fields = ("title", "ministry", "gl_number", "account_name", "notes")
    readonly_fields = ("result", "created_at", "updated_at")
    ordering = ("-updated_at",)
