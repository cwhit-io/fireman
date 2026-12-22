"""Admin form for imposition templates.

Imposition templates are pairing records: they select a geometry-only
``CutterProfile``, a ``PrinterProfile`` (print settings + paper identity), and
an optional default ``PaperStock``. Geometry is edited on the cutter profile,
not here. This module also provides shared inch/points fields and widgets used
by the cutter profile and paper stock admin forms.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import forms

from .models import POINTS_PER_INCH, ImpositionTemplate

_PT = Decimal(str(POINTS_PER_INCH))
_INCH_QUANT = Decimal("0.000001")
_PT_QUANT = Decimal("0.001")

INCH_FIELDS = (
    "cut_width",
    "cut_height",
    "sheet_width",
    "sheet_height",
    "bleed",
    "margin_top",
    "margin_right",
    "margin_bottom",
    "margin_left",
    "barcode_x",
    "barcode_y",
    "barcode_width",
    "barcode_height",
)


def _decimal_text(value):
    """Format a decimal-ish value as a compact plain-decimal string."""
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return value
    if not dec.is_finite():
        return value
    text = format(dec.quantize(_INCH_QUANT, rounding=ROUND_HALF_UP), "f")
    text = text.rstrip("0").rstrip(".")
    return text or "0"


def points_to_inches_text(value):
    """Return a compact inch string for a stored points value."""
    if value is None:
        return None
    return _decimal_text(Decimal(str(value)) / _PT)


def _inches_to_points(value):
    return (Decimal(str(value)) * _PT).quantize(_PT_QUANT, rounding=ROUND_HALF_UP)


class InchesDecimalField(forms.DecimalField):
    """Decimal field entered in inches; ``to_python`` returns points."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_digits", 12)
        kwargs.setdefault("decimal_places", 6)
        kwargs.setdefault("required", False)
        kwargs.setdefault("min_value", Decimal("0"))
        kwargs.setdefault("widget", forms.NumberInput(attrs={"step": "0.000001"}))
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        parsed = super().to_python(value)
        if parsed in self.empty_values:
            return None
        return _inches_to_points(parsed)

    def validate(self, value):
        # ``value`` is already in points here; model max_digits covers the
        # stored range, so just run the standard DecimalField validation.
        super().validate(value)


class SizeSelect(forms.Select):
    """Select that exposes unified Size dimensions to preview/admin scripts."""

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"]["data-width-in"] = _decimal_text(instance.width_in)
            option["attrs"]["data-height-in"] = _decimal_text(instance.height_in)
        return option


class CutterProfileSelect(forms.Select):
    """Select exposing cutter profile geometry/barcode to the template preview."""

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        instance = getattr(value, "instance", None)
        if instance is None:
            return option
        attrs_out = option["attrs"]
        if instance.sheet_size_id:
            attrs_out["data-sheet-width-in"] = points_to_inches_text(
                instance.sheet_size.width
            )
            attrs_out["data-sheet-height-in"] = points_to_inches_text(
                instance.sheet_size.height
            )
        if instance.cut_size_id:
            attrs_out["data-cut-width-in"] = points_to_inches_text(
                instance.cut_size.width
            )
            attrs_out["data-cut-height-in"] = points_to_inches_text(
                instance.cut_size.height
            )
        for field in (
            "bleed",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
            "gutter_horizontal",
            "gutter_vertical",
            "barcode_x",
            "barcode_y",
            "barcode_width",
            "barcode_height",
        ):
            value_pt = getattr(instance, field)
            if value_pt is not None:
                attrs_out[f"data-{field.replace('_', '-')}-in"] = points_to_inches_text(
                    value_pt
                )
        attrs_out["data-columns"] = str(instance.columns)
        attrs_out["data-rows"] = str(instance.rows)
        attrs_out["data-print-barcode"] = "1" if instance.print_barcode else "0"
        attrs_out["data-duplo-code"] = instance.duplo_code or ""
        return option


class ImpositionTemplateAdminForm(forms.ModelForm):
    """Clean pairing screen: choose cutter geometry + print/media profiles."""

    class Meta:
        model = ImpositionTemplate
        fields = [
            "name",
            "product_category",
            "is_published",
            "notes",
            "cutter_profile",
            "printer_profile",
            "paper_stock",
            "allow_mailmerge",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].label = "Template name"
        self.fields[
            "name"
        ].help_text = "Unique, descriptive name (e.g. S13_3.5x2_24up_Business_Card)."
        self.fields["product_category"].label = "Product category"
        self.fields[
            "product_category"
        ].help_text = "Group this template under a product category for staff."
        self.fields["is_published"].label = "Published"
        self.fields[
            "is_published"
        ].help_text = "Published templates are available to staff and actions."
        self.fields["notes"].label = "Notes"
        self.fields[
            "notes"
        ].help_text = (
            "Optional short note shown next to the size in the template picker."
        )
        self.fields["notes"].widget.attrs.setdefault("rows", 3)
        self.fields["cutter_profile"].label = "Cutter profile"
        self.fields["cutter_profile"].help_text = (
            "Geometry-only cutter profile: press sheet, cut size, bleed, "
            "margins, gutters, grid, Duplo code, and barcode placement."
        )
        self.fields["cutter_profile"].widget = CutterProfileSelect()
        self.fields["cutter_profile"].widget.choices = self.fields[
            "cutter_profile"
        ].choices
        self.fields["printer_profile"].label = "Printer profile"
        self.fields["printer_profile"].help_text = (
            "Print settings (copies, duplex, color, finishing, Fiery options) "
            "and linked PaperStock media identity."
        )
        self.fields["paper_stock"].label = "Default paper stock"
        self.fields["paper_stock"].help_text = (
            "Optional job default; may be overridden per job when it fits the "
            "cutter sheet. Leave blank to use the PrinterProfile's stock."
        )
        self.fields["allow_mailmerge"].label = "Allow in mail merge"
        self.fields[
            "allow_mailmerge"
        ].help_text = "Let this template be picked for mail merge jobs."
