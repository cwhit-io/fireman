"""Impose admin: Products (one per final cut size) and Categories.

The Option A structure derives a product's sellable options from active
CutterProfiles (matching cut dimensions) paired with active PaperStocks
(matching sheet dimensions) — see ``apps/impose/options.py``. The old Size
and ImpositionTemplate admin screens are retired; their URLs redirect to
these screens (see ``core/admin_site.py``).
"""

import mimetypes

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html, format_html_join, mark_safe
from django.utils.text import slugify

from apps.routing.fiery_options import (
    PRODUCT_FIERY_OPTION_KEYS,
    PRODUCT_FIERY_OPTION_SECTIONS,
    format_fiery_option_summary,
)
from apps.routing.properties import (
    get_cached_fiery_properties,
    validate_fiery_attributes,
)
from core.admin_mixins import ImportExportAdminMixin

from .forms import InchesDecimalField, points_to_inches_text
from .models import Product, ProductCategory
from .options import derive_option_groups


def _published_icon(published: bool):
    # Constant markup. format_html() rejects a call with no placeholders.
    if published:
        return mark_safe('<span class="ember-flag-on">Published</span>')
    return mark_safe('<span class="ember-flag-off">Draft</span>')


@admin.action(description="Publish selected")
def publish_selected(modeladmin, request, queryset):
    updated = queryset.update(is_published=True)
    modeladmin.message_user(request, f"{updated} item(s) published.", messages.SUCCESS)


@admin.action(description="Unpublish selected")
def unpublish_selected(modeladmin, request, queryset):
    updated = queryset.update(is_published=False)
    modeladmin.message_user(
        request, f"{updated} item(s) unpublished.", messages.SUCCESS
    )


@admin.action(description="Mark selected as featured")
def feature_selected(modeladmin, request, queryset):
    updated = queryset.update(is_featured=True)
    modeladmin.message_user(
        request, f"{updated} product(s) marked as featured.", messages.SUCCESS
    )


@admin.action(description="Remove featured from selected")
def unfeature_selected(modeladmin, request, queryset):
    updated = queryset.update(is_featured=False)
    modeladmin.message_user(
        request, f"{updated} product(s) removed from featured.", messages.SUCCESS
    )


@admin.action(description="Duplicate selected product")
def duplicate_product_selected(modeladmin, request, queryset):
    """Open the add form pre-filled from one selected product."""
    if queryset.count() != 1:
        modeladmin.message_user(
            request,
            "Select exactly one product to duplicate.",
            level=messages.WARNING,
        )
        return None
    source = queryset.first()
    add_url = reverse("admin:impose_product_add")
    return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")


FIERY_FIELD_PREFIX = "fiery_opt__"


class ProductAdminForm(forms.ModelForm):
    """Product form: final size in inches plus structured Fiery option dropdowns."""

    final_width = InchesDecimalField(label="Final width (in)", required=True)
    final_height = InchesDecimalField(label="Final height (in)", required=True)

    class Meta:
        model = Product
        fields = [
            "name",
            "final_width",
            "final_height",
            "category",
            "thumbnail",
            "canva_template_url",
            "is_published",
            "is_active",
            "is_featured",
            "notes",
            "default_cutter_profile",
            "default_paper_stock",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        initial = kwargs.get("initial") or {}

        # Existing Fiery options (from saved instance or duplicate initial data).
        existing_opts: dict[str, str] = {}
        if (
            self.instance
            and self.instance.pk
            and isinstance(self.instance.fiery_options, dict)
        ):
            existing_opts = {
                str(k): str(v)
                for k, v in self.instance.fiery_options.items()
                if v not in (None, "")
            }
        elif isinstance(initial.get("fiery_options"), dict):
            existing_opts = {
                str(k): str(v)
                for k, v in initial["fiery_options"].items()
                if v not in (None, "")
            }

        # Preserve any non-catalog / custom keys that might already be stored.
        self._preserved_custom_fiery_options = {
            k: v for k, v in existing_opts.items() if k not in PRODUCT_FIERY_OPTION_KEYS
        }

        # Dynamically register a ChoiceField for every Product Fiery PPD option.
        for _section_title, opts in PRODUCT_FIERY_OPTION_SECTIONS:
            for key, label, raw_choices in opts:
                field_name = f"{FIERY_FIELD_PREFIX}{key}"
                choices = [("", "— inherit (stock / printer default) —")]
                seen_vals = {""}
                for val, val_label in raw_choices:
                    if not val or val in seen_vals:
                        continue
                    choices.append((val, val_label))
                    seen_vals.add(val)
                current_val = existing_opts.get(key, "")
                if current_val and current_val not in seen_vals:
                    choices.append((current_val, f"{current_val} (stored)"))
                self.fields[field_name] = forms.ChoiceField(
                    label=label,
                    required=False,
                    choices=choices,
                    initial=current_val,
                    widget=forms.Select(
                        attrs={
                            "class": "fiery-opt-select",
                            "data-fiery-key": key,
                            "data-fiery-label": label,
                        }
                    ),
                )

        if self.is_bound:
            return
        if self.instance and self.instance.pk:
            # Change form: model_to_dict put points in initial; show inches.
            for name in ("final_width", "final_height"):
                if name not in initial:
                    self.initial[name] = points_to_inches_text(
                        getattr(self.instance, name)
                    )

    def clean(self):
        cleaned = super().clean()
        fiery_options = dict(self._preserved_custom_fiery_options)
        for _section_title, opts in PRODUCT_FIERY_OPTION_SECTIONS:
            for key, _label, _choices in opts:
                field_name = f"{FIERY_FIELD_PREFIX}{key}"
                val = str(cleaned.get(field_name) or "").strip()
                if val:
                    fiery_options[key] = val

        if fiery_options:
            props = get_cached_fiery_properties()
            if props:
                errors = validate_fiery_attributes(fiery_options, props)
                if errors:
                    raise forms.ValidationError(
                        "Fiery option conflict: " + "; ".join(errors)
                    )

        cleaned["fiery_options"] = fiery_options
        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.fiery_options = dict(self.cleaned_data.get("fiery_options") or {})
        if commit:
            instance.save()
            self.save_m2m()
        return instance

    def fiery_option_groups(self):
        """Return structured section metadata for rendering Fiery dropdowns."""
        groups = []
        for section_title, opts in PRODUCT_FIERY_OPTION_SECTIONS:
            items = []
            set_count = 0
            for key, label, _choices in opts:
                field_name = f"{FIERY_FIELD_PREFIX}{key}"
                bound = self[field_name]
                val = str(bound.value() or "").strip()
                is_set = bool(val)
                if is_set:
                    set_count += 1
                items.append(
                    {
                        "bound": bound,
                        "key": key,
                        "label": label,
                        "is_set": is_set,
                    }
                )
            groups.append(
                {
                    "title": section_title,
                    "slug": slugify(section_title),
                    "total_count": len(items),
                    "set_count": set_count,
                    "open_by_default": section_title == "Finishing" or set_count > 0,
                    "fields": items,
                }
            )
        return groups


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductAdminForm
    change_form_template = "admin/impose/product/change_form.html"
    list_display = [
        "name",
        "final_size_column",
        "category",
        "options_column",
        "fiery_options_column",
        "is_featured",
        "published_status",
        "is_active",
        "thumbnail_preview",
        "updated_at",
    ]
    list_editable = ["is_featured"]
    list_filter = ["is_featured", "is_published", "is_active", "category"]
    search_fields = ["name", "notes"]
    list_select_related = ["category"]
    ordering = ["final_width", "final_height"]
    readonly_fields = [
        "derived_options_preview",
        "created_at",
        "updated_at",
    ]
    actions = [
        duplicate_product_selected,
        feature_selected,
        unfeature_selected,
        publish_selected,
        unpublish_selected,
    ]
    fieldsets = [
        (
            "Identity",
            {
                "fields": [
                    "name",
                    ("final_width", "final_height"),
                    "category",
                ],
                "description": (
                    "One product per final (cut) size. Enter the finished size "
                    "in inches; Ember stores points (1 pt = 1/72 in). The size "
                    "pair is unique."
                ),
            },
        ),
        (
            "Display",
            {
                "fields": [
                    "thumbnail",
                    "canva_template_url",
                    ("is_published", "is_active", "is_featured"),
                    "notes",
                ],
                "description": (
                    "Published, active products appear on the public Templates "
                    "page with their thumbnail and Canva link. Featured "
                    "products are highlighted at the top of the product selector."
                ),
            },
        ),
        (
            "Defaults",
            {
                "fields": ["default_cutter_profile", "default_paper_stock"],
                "description": (
                    "Optional default cutter profile + paper stock pairing for "
                    "this product's derived options. Leave blank when the "
                    "default should stay ambiguous."
                ),
            },
        ),
        (
            "Derived options",
            {
                "fields": ["derived_options_preview"],
                "description": (
                    "Sellable options are derived, not stored: every active "
                    "cutter profile whose cut size matches this product's final "
                    "size in either orientation, paired with every active paper "
                    "stock whose sheet size matches that profile's sheet size "
                    "in either orientation."
                ),
            },
        ),
        (
            "Timestamps",
            {
                "fields": [("created_at", "updated_at")],
                "classes": ["collapse"],
            },
        ),
    ]

    @admin.display(description="Final size", ordering="final_width")
    def final_size_column(self, obj):
        return obj.label

    @admin.display(description="Status")
    def published_status(self, obj):
        return _published_icon(obj.is_published)

    @admin.display(description="Derived options")
    def options_column(self, obj):
        groups = derive_option_groups(obj)
        if not groups:
            return mark_safe(
                '<span class="ember-option-warning">'
                "none — warning: no derived options"
                "</span>"
            )
        total = sum(len(group.options) for group in groups)
        return f"{len(groups)} profile(s), {total} option(s)"

    @admin.display(description="Fiery options")
    def fiery_options_column(self, obj):
        items = format_fiery_option_summary(obj.fiery_options)
        if not items:
            return "—"
        preview = ", ".join(f"{label}: {val}" for _, label, val in items[:3])
        if len(items) > 3:
            preview += f" (+{len(items) - 3})"
        return preview

    @admin.display(description="Thumbnail")
    def thumbnail_preview(self, obj):
        if obj.thumbnail:
            return format_html(
                '<img class="ember-thumb" src="{}" alt="">',
                reverse("admin:impose_product_thumbnail", args=[obj.pk]),
            )
        return "—"

    @admin.display(description="Derived options")
    def derived_options_preview(self, obj):
        if not obj.pk:
            return "Save this product to see its derived options."
        groups = derive_option_groups(obj)
        if not groups:
            # Constant markup. format_html() rejects a call with no placeholders.
            return mark_safe(
                '<div class="ember-option-warning">'
                "<strong>No derived options.</strong> No active cutter profile "
                "cuts this final size, or no active paper stock matches a "
                "matching profile's sheet size. Check Cutter Profiles and "
                "Paper Stocks."
                "</div>"
            )
        blocks = []
        for group in groups:
            profile_url = reverse(
                "admin:cutter_cutterprofile_change", args=[group.cutter_profile.pk]
            )
            stock_items = format_html_join(
                "",
                "<li>{}</li>",
                (
                    (
                        format_html(
                            '<a href="{}">{}</a> '
                            '<span class="ember-option-meta">{}</span>',
                            reverse(
                                "admin:estimates_paperstock_change",
                                args=[option.paper_stock_id],
                            ),
                            option.paper_stock_name,
                            option.paper_stock_key,
                        ),
                    )
                    for option in group.options
                ),
            )
            blocks.append(
                format_html(
                    '<div class="ember-option-group">'
                    '<div class="ember-option-head">'
                    '<a href="{}">{}</a>'
                    '<span class="ember-option-meta">{} · {} sheet · {} stock(s)</span>'
                    "</div>"
                    "<ul>{}</ul>"
                    "</div>",
                    profile_url,
                    group.cutter_profile.name,
                    group.crease_label,
                    group.sheet_label,
                    len(group.options),
                    stock_items,
                )
            )
        return format_html(
            '<div class="ember-options">{}</div>', mark_safe("".join(blocks))
        )

    def get_urls(self):
        custom = [
            path(
                "<int:pk>/thumbnail/",
                self.admin_site.admin_view(self.thumbnail_view),
                name="impose_product_thumbnail",
            ),
            path(
                "<int:pk>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="impose_product_duplicate",
            ),
        ]
        return custom + super().get_urls()

    def thumbnail_view(self, request, pk):
        if not self.has_view_permission(request):
            raise PermissionDenied
        obj = get_object_or_404(Product, pk=pk)
        if not obj.thumbnail:
            raise Http404("Thumbnail not found.")
        try:
            fh = obj.thumbnail.open("rb")
        except OSError as exc:
            raise Http404("Thumbnail file missing.") from exc
        content_type, _ = mimetypes.guess_type(obj.thumbnail.name)
        response = FileResponse(
            fh, content_type=content_type or "application/octet-stream"
        )
        response["Cache-Control"] = "private, max-age=3600"
        return response

    def duplicate_view(self, request, pk):
        if not self.has_add_permission(request):
            raise PermissionDenied
        source = get_object_or_404(Product, pk=pk)
        add_url = reverse("admin:impose_product_add")
        return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")

    @staticmethod
    def _unique_copy_name(name):
        base = (name or "Product").strip() or "Product"
        suffix = " (copy)"
        candidate = f"{base[: 100 - len(suffix)]}{suffix}"
        if not Product.objects.filter(name=candidate).exists():
            return candidate
        counter = 2
        while True:
            suffix = f" (copy {counter})"
            candidate = f"{base[: 100 - len(suffix)]}{suffix}"
            if not Product.objects.filter(name=candidate).exists():
                return candidate
            counter += 1

    def get_changeform_initial_data(self, request):
        duplicate = request.GET.get("duplicate")
        if duplicate:
            source = Product.objects.filter(pk=duplicate).first()
            if source is not None:
                return {
                    "name": self._unique_copy_name(source.name),
                    "final_width": points_to_inches_text(source.final_width),
                    "final_height": points_to_inches_text(source.final_height),
                    "category": source.category_id,
                    "canva_template_url": source.canva_template_url,
                    "is_published": source.is_published,
                    "is_active": source.is_active,
                    "notes": source.notes,
                    "default_cutter_profile": source.default_cutter_profile_id,
                    "default_paper_stock": source.default_paper_stock_id,
                    "fiery_options": dict(source.fiery_options or {}),
                }
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("is_published", True)
        initial.setdefault("is_active", True)
        return initial

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = extra_context or {}
        if object_id is None:
            duplicate = request.GET.get("duplicate")
            if duplicate:
                source = Product.objects.filter(pk=duplicate).first()
                if source is not None:
                    extra_context["duplicate_source"] = source
        return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(ProductCategory)
class ProductCategoryAdmin(ImportExportAdminMixin, admin.ModelAdmin):
    """Categories: the product groupings shown on the public page."""

    list_display = ["name", "product_count", "description"]
    search_fields = ["name"]
    import_label = "Product Categories"
    export_filename = "product_categories.json"
    export_key = "product_categories"

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_product_count=Count("products"))

    @admin.display(description="Products", ordering="_product_count")
    def product_count(self, obj):
        return getattr(obj, "_product_count", 0)

    def obj_to_dict(self, obj):
        return {"name": obj.name, "description": obj.description}

    def dict_to_obj(self, d, overwrite):
        name = (d.get("name") or "").strip()
        if not name:
            return ("error", "Skipped entry with missing name.")
        existing = ProductCategory.objects.filter(name=name).first()
        if existing:
            if overwrite:
                existing.description = d.get("description", "")
                existing.save()
                return ("updated", None)
            return ("skipped", None)
        ProductCategory.objects.create(name=name, description=d.get("description", ""))
        return ("created", None)
