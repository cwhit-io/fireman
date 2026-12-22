from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models

POINTS_PER_INCH = 72.0


class CutterProgram(models.Model):
    """Represents a DC-646 cutter program."""

    name = models.CharField(max_length=100, unique=True)
    duplo_code = models.CharField(
        max_length=50, help_text="Program ID/barcode value for the DC-646"
    )
    description = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Barcode placement on the imposed sheet (points, origin = bottom-left).
    # When set, the TIF barcode for this program is stamped at this position
    # during imposition, overriding any barcode coordinates on the template.
    barcode_x = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Barcode left edge on the sheet, in points (leave blank to use template default)",
    )
    barcode_y = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Barcode bottom edge on the sheet, in points (leave blank to use template default)",
    )
    # DC-646 barcode block defaults: 1.25\" × 0.35\"
    barcode_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=90.0,
        help_text='Barcode block width in points (default 90 pt = 1.25")',
    )
    barcode_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=25.2,
        help_text='Barcode block height in points (default 25.2 pt = 0.35")',
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "Cutter Program"
        verbose_name_plural = "Cutter Programs"

    def __str__(self):
        return f"{self.name} ({self.duplo_code})"


class CutterProfile(models.Model):
    """Geometry-only cutter profile (paper-agnostic).

    Absorbs the old ``CutterProgram`` metadata (duplo/task code, barcode
    placement) and the geometry + grid previously stored on
    ``ImpositionTemplate``. It never references paper, tray, duplex, or
    routing settings.
    """

    name = models.CharField(max_length=100, unique=True)
    duplo_code = models.CharField(
        max_length=50,
        blank=True,
        help_text="Duplo DC-646 task number / barcode value.",
    )
    active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    # ── Geometry (points; origin bottom-left) ──────────────────────────────
    sheet_size = models.ForeignKey(
        "impose.Size",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cutter_profiles_sheet",
        help_text="Press sheet size.",
    )
    cut_size = models.ForeignKey(
        "impose.Size",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cutter_profiles_cut",
        help_text="Finished/trimmed cell size (excluding bleed).",
    )
    bleed = models.DecimalField(max_digits=6, decimal_places=3, default=Decimal("0"))
    margin_top = models.DecimalField(
        max_digits=6, decimal_places=3, default=Decimal("0")
    )
    margin_right = models.DecimalField(
        max_digits=6, decimal_places=3, default=Decimal("0")
    )
    margin_bottom = models.DecimalField(
        max_digits=6, decimal_places=3, default=Decimal("0")
    )
    margin_left = models.DecimalField(
        max_digits=6, decimal_places=3, default=Decimal("0")
    )
    gutter_horizontal = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        help_text="Gap between adjacent columns, in points.",
    )
    gutter_vertical = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        help_text="Gap between adjacent rows, in points.",
    )
    columns = models.PositiveSmallIntegerField(default=1)
    rows = models.PositiveSmallIntegerField(default=1)

    # ── Barcode placement ──────────────────────────────────────────────────
    barcode_x = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Barcode left edge from the sheet left, in points.",
    )
    barcode_y = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Barcode bottom edge from the sheet bottom, in points.",
    )
    barcode_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=Decimal("90.0"),
        help_text='Code 39 barcode block width in points (DC-646 default 90 pt = 1.25").',
    )
    barcode_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=Decimal("25.2"),
        help_text='Code 39 barcode block height in points (DC-646 default 25.2 pt = 0.35").',
    )
    print_barcode = models.BooleanField(
        default=True,
        help_text="Stamp the barcode overlay during imposition.",
    )

    # ── Optional Duplo end-game structured line lists ───────────────────────
    crease_lines = models.JSONField(default=list, blank=True)
    slit_lines = models.JSONField(default=list, blank=True)
    perforation_lines = models.JSONField(default=list, blank=True)

    # Stage 1 bridge to the old cutter program row (retired in Stage 2).
    legacy_cutter_program = models.ForeignKey(
        CutterProgram,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cutter_profiles",
        help_text="Legacy CutterProgram this profile was backfilled from.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Cutter Profile"
        verbose_name_plural = "Cutter Profiles"

    def __str__(self):
        code = f" [{self.duplo_code}]" if self.duplo_code else ""
        return f"{self.name}{code}"

    @property
    def effective_sheet_dims(self):
        if self.sheet_size_id is None:
            return None
        return (self.sheet_size.width, self.sheet_size.height)

    @property
    def effective_cut_dims(self):
        if self.cut_size_id is None:
            return None
        return (self.cut_size.width, self.cut_size.height)

    @property
    def effective_sheet_width(self):
        dims = self.effective_sheet_dims
        return dims[0] if dims else None

    @property
    def effective_sheet_height(self):
        dims = self.effective_sheet_dims
        return dims[1] if dims else None

    @property
    def effective_cut_width(self):
        dims = self.effective_cut_dims
        return dims[0] if dims else None

    @property
    def effective_cut_height(self):
        dims = self.effective_cut_dims
        return dims[1] if dims else None

    @property
    def cell_width(self):
        cut = self.effective_cut_width
        if cut is None:
            return None
        return cut + 2 * (self.bleed or Decimal("0"))

    @property
    def cell_height(self):
        cut = self.effective_cut_height
        if cut is None:
            return None
        return cut + 2 * (self.bleed or Decimal("0"))

    @property
    def grid_fits_sheet(self):
        sheet = self.effective_sheet_dims
        cell_w = self.cell_width
        cell_h = self.cell_height
        if not sheet or cell_w is None or cell_h is None:
            return True
        cols = self.columns or 1
        rows = self.rows or 1
        grid_w = cols * cell_w + max(0, cols - 1) * (
            self.gutter_horizontal or Decimal("0")
        )
        grid_h = rows * cell_h + max(0, rows - 1) * (
            self.gutter_vertical or Decimal("0")
        )
        return grid_w <= sheet[0] and grid_h <= sheet[1]

    def sheet_matches_paper_stock(self, stock) -> bool:
        """True when this profile's sheet size equals the stock's sheet size."""
        if stock is None or stock.sheet_size_id is None or self.sheet_size_id is None:
            return False
        return self.sheet_size_id == stock.sheet_size_id or (
            self.sheet_size.width == stock.sheet_size.width
            and self.sheet_size.height == stock.sheet_size.height
        )

    def clean(self):
        super().clean()
        errors = {}
        for field_name in (
            "bleed",
            "margin_top",
            "margin_right",
            "margin_bottom",
            "margin_left",
            "gutter_horizontal",
            "gutter_vertical",
        ):
            value = getattr(self, field_name)
            if value is not None and value < 0:
                errors[field_name] = "Must not be negative."
        if self.columns is None or self.columns < 1:
            errors["columns"] = "Columns must be at least 1."
        if self.rows is None or self.rows < 1:
            errors["rows"] = "Rows must be at least 1."
        if self.barcode_width is not None and self.barcode_width <= 0:
            errors["barcode_width"] = "Barcode width must be greater than zero."
        if self.barcode_height is not None and self.barcode_height <= 0:
            errors["barcode_height"] = "Barcode height must be greater than zero."
        for field_name in ("crease_lines", "slit_lines", "perforation_lines"):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, list):
                errors[field_name] = "Must be a JSON list of line definitions."

        sheet = self.effective_sheet_dims
        cut = self.effective_cut_dims
        if sheet is not None:
            if sheet[0] <= 0 or sheet[1] <= 0:
                errors["sheet_size"] = "Sheet dimensions must be greater than zero."
        if cut is not None:
            if cut[0] <= 0 or cut[1] <= 0:
                errors["cut_size"] = "Cut dimensions must be greater than zero."
        if not errors and sheet is not None and cut is not None:
            bleed = self.bleed or Decimal("0")
            cell_w = float(cut[0]) + 2 * float(bleed)
            cell_h = float(cut[1]) + 2 * float(bleed)
            cols = int(self.columns)
            rows = int(self.rows)
            gutter_h = float(self.gutter_horizontal or 0)
            gutter_v = float(self.gutter_vertical or 0)
            grid_w = cols * cell_w + max(0, cols - 1) * gutter_h
            grid_h = rows * cell_h + max(0, rows - 1) * gutter_v
            if grid_w > float(sheet[0]) + 1e-6:
                cw_in = round(cell_w / POINTS_PER_INCH, 4)
                sw_in = round(float(sheet[0]) / POINTS_PER_INCH, 4)
                errors["columns"] = (
                    f'{cols} column(s) × {cw_in:g}" cell = '
                    f'{round(grid_w / POINTS_PER_INCH, 4):g}" exceeds sheet '
                    f'width {sw_in:g}"'
                )
            if grid_h > float(sheet[1]) + 1e-6:
                ch_in = round(cell_h / POINTS_PER_INCH, 4)
                sh_in = round(float(sheet[1]) / POINTS_PER_INCH, 4)
                errors["rows"] = (
                    f'{rows} row(s) × {ch_in:g}" cell = '
                    f'{round(grid_h / POINTS_PER_INCH, 4):g}" exceeds sheet '
                    f'height {sh_in:g}"'
                )
        if errors:
            raise ValidationError(errors)
