"""Admin form for imposition templates.

Geometry is stored in points on the model, but staff think in inches. The
``InchesDecimalField`` form fields show and accept inches and convert to
points for the model. Named ``PrintSize`` foreign keys remain authoritative:
their dimensions overwrite the manual fallback values on save.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import forms

from .models import POINTS_PER_INCH, ImpositionTemplate

_PT = Decimal(str(POINTS_PER_INCH))
_INCH_QUANT = Decimal("0.0001")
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
        kwargs.setdefault("max_digits", 10)
        kwargs.setdefault("decimal_places", 4)
        kwargs.setdefault("required", False)
        kwargs.setdefault("min_value", Decimal("0"))
        kwargs.setdefault("widget", forms.NumberInput(attrs={"step": "0.001"}))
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


class PrintSizeSelect(forms.Select):
    """Select that exposes PrintSize dimensions to the live preview script."""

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
            option["attrs"]["data-size-type"] = instance.size_type
        return option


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


class CutterProgramSelect(forms.Select):
    """Select that exposes cutter barcode placement to the preview script."""

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        instance = getattr(value, "instance", None)
        if instance is not None:
            if instance.barcode_x is not None:
                option["attrs"]["data-barcode-x-in"] = points_to_inches_text(
                    instance.barcode_x
                )
            if instance.barcode_y is not None:
                option["attrs"]["data-barcode-y-in"] = points_to_inches_text(
                    instance.barcode_y
                )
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
        if instance is not None:
            if instance.sheet_size_id:
                option["attrs"]["data-sheet-width-in"] = points_to_inches_text(
                    instance.sheet_size.width
                )
                option["attrs"]["data-sheet-height-in"] = points_to_inches_text(
                    instance.sheet_size.height
                )
            option["attrs"]["data-duplo-code"] = instance.duplo_code or ""
        return option


def _print_size_label(obj):
    dims = obj.label
    if obj.name == dims:
        return obj.name
    return f"{obj.name} ({dims})"


class ImpositionTemplateAdminForm(forms.ModelForm):
    """Grouped, live-friendly admin form for imposition templates."""

    cut_width = InchesDecimalField(
        label="Cut width (in)",
        help_text="Finished width in inches. Ignored when a Cut Size is selected.",
    )
    cut_height = InchesDecimalField(
        label="Cut height (in)",
        help_text="Finished height in inches. Ignored when a Cut Size is selected.",
    )
    sheet_width = InchesDecimalField(
        label="Sheet width (in)",
        help_text="Press sheet width in inches. Ignored when a Sheet Size is selected.",
    )
    sheet_height = InchesDecimalField(
        label="Sheet height (in)",
        help_text="Press sheet height in inches. Ignored when a Sheet Size is selected.",
    )
    bleed = InchesDecimalField(
        label="Bleed (in)",
        help_text=(
            "Uniform bleed on all sides, in inches. 0.125 in is the shop standard "
            "(0.25 in total added to each cell)."
        ),
    )
    margin_top = InchesDecimalField(label="Top margin (in)")
    margin_right = InchesDecimalField(label="Right margin (in)")
    margin_bottom = InchesDecimalField(label="Bottom margin (in)")
    margin_left = InchesDecimalField(label="Left margin (in)")
    barcode_x = InchesDecimalField(
        label="Barcode X (in from left)",
        help_text="Fallback only: a cutter program with coordinates overrides this.",
    )
    barcode_y = InchesDecimalField(
        label="Barcode Y (in from bottom)",
        help_text="Fallback only: a cutter program with coordinates overrides this.",
    )
    barcode_width = InchesDecimalField(
        label="Barcode width (in)",
        help_text="Code 39 block width. DC-646 default is 1.25 in.",
    )
    barcode_height = InchesDecimalField(
        label="Barcode height (in)",
        help_text="Code 39 block height. DC-646 default is 0.35 in.",
    )

    class Meta:
        model = ImpositionTemplate
        fields = [
            "name",
            "product_category",
            "is_published",
            "notes",
            "cut_size",
            "sheet_size",
            "bleed",
            "columns",
            "rows",
            "cutter_program",
            "print_barcode",
            "barcode_x",
            "barcode_y",
            "barcode_width",
            "barcode_height",
            "routing_preset",
            "cutter_profile",
            "printer_profile",
            "paper_stock",
            "allow_mailmerge",
            "cut_width",
            "cut_height",
            "sheet_width",
            "sheet_height",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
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
                    self.initial[name] = _decimal_text(value)
                else:
                    self.initial[name] = points_to_inches_text(value)

        if (
            not self.is_bound
            and getattr(self.instance, "pk", None)
            and getattr(self.instance, "cutter_profile_id", None)
        ):
            profile = self.instance.cutter_profile
            if profile is not None:
                if profile.sheet_size_id is not None:
                    self.initial["sheet_width"] = points_to_inches_text(
                        profile.sheet_size.width
                    )
                    self.initial["sheet_height"] = points_to_inches_text(
                        profile.sheet_size.height
                    )
                if profile.cut_size_id is not None:
                    self.initial["cut_width"] = points_to_inches_text(
                        profile.cut_size.width
                    )
                    self.initial["cut_height"] = points_to_inches_text(
                        profile.cut_size.height
                    )
                for name in (
                    "bleed",
                    "margin_top",
                    "margin_right",
                    "margin_bottom",
                    "margin_left",
                    "barcode_x",
                    "barcode_y",
                    "barcode_width",
                    "barcode_height",
                ):
                    value = getattr(profile, name)
                    self.initial[name] = (
                        points_to_inches_text(value) if value is not None else ""
                    )
                self.initial["columns"] = profile.columns
                self.initial["rows"] = profile.rows
                self.initial["print_barcode"] = profile.print_barcode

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

        for name, label, help_text in (
            (
                "cut_size",
                "Cut size",
                "Finished product size. Dimensions are pulled from the selected "
                "Print Size.",
            ),
            (
                "sheet_size",
                "Sheet size",
                "Press sheet size. Dimensions are pulled from the selected Print Size.",
            ),
        ):
            field = self.fields[name]
            field.label = label
            field.help_text = help_text
            field.label_from_instance = _print_size_label
            field.widget = PrintSizeSelect()
            field.widget.choices = field.choices

        self.fields["columns"].label = "Columns"
        self.fields[
            "columns"
        ].help_text = "Number of cells across the sheet (at least 1)."
        self.fields["rows"].label = "Rows"
        self.fields["rows"].help_text = "Number of cells down the sheet (at least 1)."

        cutter_field = self.fields["cutter_program"]
        cutter_field.label = "Cutter program"
        cutter_field.help_text = (
            "Supplies the DC-646 barcode value and, if set, the barcode position."
        )
        cutter_field.widget = CutterProgramSelect()
        cutter_field.widget.choices = cutter_field.choices
        self.fields["print_barcode"].label = "Print barcode overlay"
        self.fields["print_barcode"].help_text = (
            "Overlay the barcode on each sheet when imposing. The barcode number "
            "still appears in the filename sent to the Fiery."
        )
        self.fields["routing_preset"].label = "Printer preset"
        self.fields["routing_preset"].help_text = (
            "Printer preset (paper and Fiery options) used when routing jobs "
            "from this template."
        )
        self.fields["cutter_profile"].label = "Cutter profile"
        self.fields[
            "cutter_profile"
        ].help_text = "Geometry-only cutter profile (Stage 1 pairing)."
        self.fields["cutter_profile"].widget = CutterProfileSelect()
        self.fields["cutter_profile"].widget.choices = self.fields[
            "cutter_profile"
        ].choices
        self.fields["printer_profile"].label = "Printer profile"
        self.fields[
            "printer_profile"
        ].help_text = "Print settings profile linked to a PaperStock (Stage 1 pairing)."
        self.fields["paper_stock"].label = "Default paper stock"
        self.fields[
            "paper_stock"
        ].help_text = (
            "Default paper stock for jobs from this template (Stage 1 pairing)."
        )
        self.fields["allow_mailmerge"].label = "Allow in mail merge"
        self.fields[
            "allow_mailmerge"
        ].help_text = "Let this template be picked for mail merge jobs."

        self.fields["cut_width"].label = "Cut width (in)"
        self.fields["cut_height"].label = "Cut height (in)"
        self.fields["sheet_width"].label = "Sheet width (in)"
        self.fields["sheet_height"].label = "Sheet height (in)"
        self.fields["margin_top"].label = "Top margin (in)"
        self.fields["margin_right"].label = "Right margin (in)"
        self.fields["margin_bottom"].label = "Bottom margin (in)"
        self.fields["margin_left"].label = "Left margin (in)"
        for name in ("margin_top", "margin_right", "margin_bottom", "margin_left"):
            self.fields[name].help_text = "Used only when no cut dimensions exist."

    def clean(self):
        cleaned = super().clean()

        for name in (
            "bleed",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
        ):
            if cleaned.get(name) is None:
                cleaned[name] = Decimal("0")
        if cleaned.get("barcode_width") is None:
            cleaned["barcode_width"] = Decimal("90.0")
        if cleaned.get("barcode_height") is None:
            cleaned["barcode_height"] = Decimal("25.2")

        cutter_profile = cleaned.get("cutter_profile")
        if cutter_profile is not None:
            # Stage 2a: a paired CutterProfile is authoritative. Mirror its
            # geometry/barcode into the legacy duplicate columns so admin
            # writes stay clearly in sync until those fields are retired.
            if cutter_profile.sheet_size_id is not None:
                cleaned["sheet_width"] = cutter_profile.sheet_size.width
                cleaned["sheet_height"] = cutter_profile.sheet_size.height
            if cutter_profile.cut_size_id is not None:
                cleaned["cut_width"] = cutter_profile.cut_size.width
                cleaned["cut_height"] = cutter_profile.cut_size.height
            cleaned["bleed"] = cutter_profile.bleed
            cleaned["margin_top"] = cutter_profile.margin_top
            cleaned["margin_right"] = cutter_profile.margin_right
            cleaned["margin_bottom"] = cutter_profile.margin_bottom
            cleaned["margin_left"] = cutter_profile.margin_left
            cleaned["columns"] = cutter_profile.columns
            cleaned["rows"] = cutter_profile.rows
            cleaned["barcode_x"] = cutter_profile.barcode_x
            cleaned["barcode_y"] = cutter_profile.barcode_y
            cleaned["barcode_width"] = cutter_profile.barcode_width
            cleaned["barcode_height"] = cutter_profile.barcode_height
            cleaned["print_barcode"] = cutter_profile.print_barcode
            return cleaned

        cut_size = cleaned.get("cut_size")
        if cut_size:
            cleaned["cut_width"] = cut_size.width
            cleaned["cut_height"] = cut_size.height
        else:
            cut_w = cleaned.get("cut_width")
            cut_h = cleaned.get("cut_height")
            if (cut_w is None) != (cut_h is None):
                missing = "cut_height" if cut_h is None else "cut_width"
                self.add_error(
                    missing,
                    "Enter both cut dimensions, or choose a Cut Size above.",
                )

        sheet_size = cleaned.get("sheet_size")
        if sheet_size:
            cleaned["sheet_width"] = sheet_size.width
            cleaned["sheet_height"] = sheet_size.height
        else:
            sheet_w = cleaned.get("sheet_width")
            sheet_h = cleaned.get("sheet_height")
            if sheet_w is None and sheet_h is None:
                self.add_error(
                    "sheet_size",
                    "Choose a Sheet Size, or enter manual sheet dimensions below.",
                )
            elif sheet_w is None or sheet_h is None:
                missing = "sheet_width" if sheet_w is None else "sheet_height"
                self.add_error(
                    missing,
                    "Enter both sheet dimensions, or choose a Sheet Size above.",
                )

        return cleaned
