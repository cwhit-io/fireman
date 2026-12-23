from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models

POINTS_PER_INCH = 72.0


class CutterProfile(models.Model):
    """Geometry-only cutter profile (paper-agnostic).

    Holds the Duplo task/barcode metadata and all press-sheet/cut geometry
    used by imposition. It never references paper, tray, duplex, or routing
    settings.
    """

    name = models.CharField(max_length=100, unique=True)
    duplo_code = models.CharField(
        max_length=50,
        blank=True,
        help_text=(
            "Duplo DC-646 task number / barcode value, 1–250. Imposition "
            "encodes it as 3-digit Code 39 *NNNc* (start/stop, 3 data digits, "
            "modulo-43 check digit). Set the DC-646 BC reader to 3 Digits with "
            "check digit enabled."
        ),
    )
    active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    # ── Geometry dimensions (points; origin bottom-left) ───────────────────
    # Authoritative since the Size drop (lane G slice D); backfilled from the
    # retired Size FKs by cutter 0006 and re-verified before the FK drop.
    cut_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Finished cut width in points.",
    )
    cut_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Finished cut height in points.",
    )
    sheet_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Press sheet width in points.",
    )
    sheet_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Press sheet height in points.",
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
        help_text=(
            "Optional stored override: barcode block left edge from the sheet "
            "left, in points (lower-left of the 36.1 × 6 mm block including "
            "the 3 mm quiet zones). Used only when the bars land inside the "
            "Duplo zone (3–20 mm from lead/top, 25–60 mm from right) and the "
            "block is clear of artwork; otherwise Ember auto-places or refuses."
        ),
    )
    barcode_y = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text=(
            "Optional stored override: barcode block bottom edge from the "
            "sheet bottom, in points (lower-left of the full block including "
            "quiet zones; bars rise 6 mm). Used only when the bars land inside "
            "the Duplo zone and the block is clear of artwork; otherwise Ember "
            "auto-places or refuses."
        ),
    )
    barcode_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=Decimal("102.331"),
        help_text=(
            "Legacy barcode block width in points, kept for compatibility. "
            "Imposition ignores it and always draws the fixed 36.1 mm Code 39 "
            "block (102.331 pt including 3 mm quiet zones each side)."
        ),
    )
    barcode_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=Decimal("17.008"),
        help_text=(
            "Legacy barcode block height in points, kept for compatibility. "
            "Imposition ignores it and always draws the fixed 6 mm Code 39 "
            "bars (17.008 pt)."
        ),
    )
    print_barcode = models.BooleanField(
        default=True,
        help_text=(
            "Stamp the fixed Ember Code 39 block during imposition when the "
            "job number is valid (1–250). Placement is auto-computed in the "
            "Duplo DC-646 zone unless a compliant stored override is set; it "
            "is refused if the layout lacks clear lead waste or artwork space."
        ),
    )

    # ── Optional Duplo end-game structured line lists ───────────────────────
    crease_lines = models.JSONField(default=list, blank=True)
    slit_lines = models.JSONField(default=list, blank=True)
    perforation_lines = models.JSONField(default=list, blank=True)
    duplo_settings = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Validated Duplo job settings (marks, slitter/cut/crease units, "
            "slot modules/tools/patterns, machine flags, opaque bytes)."
        ),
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
        if self.sheet_width is None or self.sheet_height is None:
            return None
        return (self.sheet_width, self.sheet_height)

    @property
    def effective_cut_dims(self):
        if self.cut_width is None or self.cut_height is None:
            return None
        return (self.cut_width, self.cut_height)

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
        """True when this profile's sheet dims match the stock's sheet dims.

        Compares the denormalized columns orientation-normalized (a 180°
        swapped sheet is the same physical size) with the same 0.01 pt
        tolerance the JobSpec sheet-match validation uses.
        """
        sheet = self.effective_sheet_dims
        if stock is None or sheet is None:
            return False
        stock_w = getattr(stock, "sheet_width", None)
        stock_h = getattr(stock, "sheet_height", None)
        if stock_w is None or stock_h is None:
            return False
        profile_sorted = sorted((float(sheet[0]), float(sheet[1])))
        stock_sorted = sorted((float(stock_w), float(stock_h)))
        return (
            abs(profile_sorted[0] - stock_sorted[0]) <= 0.01
            and abs(profile_sorted[1] - stock_sorted[1]) <= 0.01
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
        if self.duplo_settings is not None and not isinstance(
            self.duplo_settings, dict
        ):
            errors["duplo_settings"] = "Must be a JSON object."
        elif self.duplo_settings:
            from .duplo import DuploFormatError, validate_duplo_settings

            try:
                validate_duplo_settings(self.duplo_settings)
            except DuploFormatError as exc:
                errors["duplo_settings"] = str(exc)

        sheet = self.effective_sheet_dims
        cut = self.effective_cut_dims
        if sheet is not None:
            if sheet[0] <= 0 or sheet[1] <= 0:
                errors["sheet_width"] = "Sheet dimensions must be greater than zero."
        if cut is not None:
            if cut[0] <= 0 or cut[1] <= 0:
                errors["cut_width"] = "Cut dimensions must be greater than zero."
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
