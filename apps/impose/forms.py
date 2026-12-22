"""Shared inch/points fields and widgets for the cutter/paper admin forms.

Geometry is edited on the cutter profile and paper stock admin screens; this
module provides the shared inch-entry decimal field, points formatting
helpers, and the Size select widget used by those forms.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import forms

from .models import POINTS_PER_INCH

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
