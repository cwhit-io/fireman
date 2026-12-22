"""Admin form for geometry-only CutterProfile.

Geometry is stored in points but staff enter inches. ``pair_template`` is an
admin-only convenience that pairs the saved profile into a template in the
same save.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import forms

from apps.impose.forms import InchesDecimalField, SizeSelect, points_to_inches_text
from apps.impose.models import ImpositionTemplate

from .models import CutterProfile

_INCH_QUANT = Decimal("0.000001")

INCH_FIELDS = (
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
)

GEOMETRY_FIELDS = (
    "sheet_size",
    "cut_size",
    "bleed",
    "margin_top",
    "margin_right",
    "margin_bottom",
    "margin_left",
    "gutter_horizontal",
    "gutter_vertical",
    "columns",
    "rows",
    "crease_lines",
    "slit_lines",
    "perforation_lines",
)


def _inch_text(value):
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return value
    if not dec.is_finite():
        return value
    text = format(dec.quantize(_INCH_QUANT, rounding=ROUND_HALF_UP), "f")
    text = text.rstrip("0").rstrip(".")
    return text or "0"


class CutterProfileAdminForm(forms.ModelForm):
    bleed = InchesDecimalField(label="Bleed (in)")
    margin_top = InchesDecimalField(label="Top margin (in)")
    margin_right = InchesDecimalField(label="Right margin (in)")
    margin_bottom = InchesDecimalField(label="Bottom margin (in)")
    margin_left = InchesDecimalField(label="Left margin (in)")
    gutter_horizontal = InchesDecimalField(label="Horizontal gutter (in)")
    gutter_vertical = InchesDecimalField(label="Vertical gutter (in)")
    barcode_x = InchesDecimalField(label="Barcode X (in from left)")
    barcode_y = InchesDecimalField(label="Barcode Y (in from bottom)")
    barcode_width = InchesDecimalField(label="Barcode width (in)")
    barcode_height = InchesDecimalField(label="Barcode height (in)")
    pair_template = forms.ModelChoiceField(
        queryset=ImpositionTemplate.objects.order_by("name"),
        required=False,
        label="Pair into template",
        help_text=("Optional: pair this cutter profile into a template when you save."),
    )

    class Meta:
        model = CutterProfile
        fields = [
            "name",
            "duplo_code",
            "active",
            "notes",
            "sheet_size",
            "cut_size",
            "bleed",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
            "gutter_horizontal",
            "gutter_vertical",
            "columns",
            "rows",
            "print_barcode",
            "barcode_x",
            "barcode_y",
            "barcode_width",
            "barcode_height",
            "crease_lines",
            "slit_lines",
            "perforation_lines",
            "duplo_settings",
        ]

    def __init__(self, *args, **kwargs):
        explicit_initial = set((kwargs.get("initial") or {}).keys())
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            for name in INCH_FIELDS:
                value = self.initial.get(name)
                if value is None:
                    continue
                if name in explicit_initial:
                    self.initial[name] = _inch_text(value)
                else:
                    self.initial[name] = points_to_inches_text(value)

        self.fields["name"].label = "Profile name"
        self.fields["duplo_code"].label = "Duplo code / task number"
        self.fields["duplo_code"].help_text = (
            "Task number printed as the barcode value; leave blank for a "
            "geometry-only template profile."
        )
        self.fields["notes"].widget.attrs.setdefault("rows", 2)
        for name, label, help_text in (
            (
                "sheet_size",
                "Sheet size",
                "Press sheet geometry. Paper stock pairings must share this size.",
            ),
            (
                "cut_size",
                "Cut size",
                "Finished/trimmed cell size (excluding bleed).",
            ),
        ):
            field = self.fields[name]
            field.label = label
            field.help_text = help_text
            field.widget = SizeSelect()
            field.widget.choices = field.choices
        self.fields["columns"].label = "Columns"
        self.fields["columns"].required = False
        self.fields["rows"].label = "Rows"
        self.fields["rows"].required = False
        for name in (
            "bleed",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
            "gutter_horizontal",
            "gutter_vertical",
        ):
            self.fields[name].help_text = "Points are stored internally; enter inches."
        self.fields["print_barcode"].label = "Print barcode overlay"
        self.fields["crease_lines"].label = "Crease lines (JSON list)"
        self.fields["slit_lines"].label = "Slit lines (JSON list)"
        self.fields["perforation_lines"].label = "Perforation lines (JSON list)"
        self.fields["duplo_settings"].label = "Duplo job settings (JSON object)"
        self.fields["duplo_settings"].help_text = (
            "Validated PC Controller settings: marks, slot modules/tools/patterns, "
            "machine flags, exact slitter/cut/crease units and opaque bytes. "
            "Imported jobs populate this automatically."
        )
        self.fields["duplo_settings"].widget.attrs.setdefault("rows", 5)
        for name in ("crease_lines", "slit_lines", "perforation_lines"):
            self.fields[name].widget.attrs.setdefault("rows", 3)

    def clean(self):
        cleaned = super().clean()
        for name in (
            "bleed",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
            "gutter_horizontal",
            "gutter_vertical",
        ):
            if cleaned.get(name) is None:
                cleaned[name] = Decimal("0")
        if cleaned.get("barcode_width") is None:
            cleaned["barcode_width"] = Decimal("90.0")
        if cleaned.get("barcode_height") is None:
            cleaned["barcode_height"] = Decimal("25.2")
        if cleaned.get("columns") is None:
            cleaned["columns"] = 1
        if cleaned.get("rows") is None:
            cleaned["rows"] = 1
        for name in ("crease_lines", "slit_lines", "perforation_lines"):
            if cleaned.get(name) is None:
                cleaned[name] = []
        if cleaned.get("duplo_settings") is None:
            cleaned["duplo_settings"] = {}

        if not self.errors:
            self._validate_paired_template_sheets(cleaned)
        return cleaned

    @staticmethod
    def _sheet_matches_stock(sheet, stock):
        if sheet is None or stock is None or stock.sheet_size_id is None:
            return False
        stock_sheet = stock.sheet_size
        if sheet.pk is not None and sheet.pk == stock_sheet.pk:
            return True
        return sheet.width == stock_sheet.width and sheet.height == stock_sheet.height

    def _validate_paired_template_sheets(self, cleaned):
        """Refuse geometry edits that invalidate an existing template pairing."""
        templates = []
        if self.instance.pk is not None and "sheet_size" in self.changed_data:
            templates.extend(
                ImpositionTemplate.objects.filter(
                    cutter_profile_id=self.instance.pk
                ).select_related(
                    "paper_stock__sheet_size",
                    "printer_profile__paper_stock__sheet_size",
                )
            )
        pair_template = cleaned.get("pair_template")
        if pair_template is not None and all(
            template.pk != pair_template.pk for template in templates
        ):
            templates.append(pair_template)
        if not templates:
            return

        sheet = cleaned.get("sheet_size")
        errors = []
        for template in templates:
            stocks = []
            if template.paper_stock_id and template.paper_stock:
                stocks.append(("paper_stock", template.paper_stock))
            if (
                template.printer_profile_id
                and template.printer_profile
                and template.printer_profile.paper_stock_id
                and template.printer_profile.paper_stock
            ):
                stocks.append(("printer_profile", template.printer_profile.paper_stock))
            for role, stock in stocks:
                if self._sheet_matches_stock(sheet, stock):
                    continue
                profile_sheet = sheet.label if sheet is not None else "unknown"
                stock_sheet = (
                    stock.sheet_size.label if stock.sheet_size_id else "unknown"
                )
                errors.append(
                    f"Template '{template.name}' {role} sheet size "
                    f"({stock_sheet}) does not match cutter profile sheet size "
                    f"({profile_sheet})."
                )
        if errors:
            raise forms.ValidationError(errors)
