from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models

POINTS_PER_INCH = 72.0


def shape_preview_box(width, height, longest=36):
    """Pixel box whose longest side is `longest`, keeping the real proportions."""
    w, h = float(width), float(height)
    if w <= 0 or h <= 0:
        return (longest, longest)
    scale = longest / max(w, h)
    return (max(1, round(w * scale)), max(1, round(h * scale)))


class ProductCategory(models.Model):
    """Lookup table for product categories (e.g. Bookmarks, Postcards, Business Cards)."""

    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Product Category"
        verbose_name_plural = "Product Categories"

    def __str__(self):
        return self.name


class Size(models.Model):
    """Unified width/height in points shared by templates, stocks, and cutters.

    ``PrintSize`` remains the staff-facing catalogue (with thumbnails and
    Canva links) for now; each ``PrintSize`` maps to one ``Size`` row so
    ``PaperStock`` and ``CutterProfile`` can reference geometry without
    duplicating dimensions.
    """

    name = models.CharField(max_length=100)
    width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        help_text="Width in points (1 pt = 1/72 in)",
    )
    height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        help_text="Height in points",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Size"
        verbose_name_plural = "Sizes"
        constraints = [
            models.UniqueConstraint(
                fields=["width", "height"],
                name="impose_size_unique_dimensions",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.label})"

    @property
    def label(self):
        """Human-readable dimensions, e.g. '3.5 × 2 in'."""
        w = round(float(self.width) / POINTS_PER_INCH, 4)
        h = round(float(self.height) / POINTS_PER_INCH, 4)
        return f"{w:g} × {h:g} in"

    @property
    def width_in(self):
        return round(float(self.width) / POINTS_PER_INCH, 4)

    @property
    def height_in(self):
        return round(float(self.height) / POINTS_PER_INCH, 4)

    @property
    def preview_box(self):
        return shape_preview_box(self.width, self.height)

    @property
    def dimensions_key(self):
        """Canonical ``(width, height)`` tuple in points."""
        return (self.width, self.height)


class PrintSize(models.Model):
    """Named size for cut sizes (finished product) or press sheet sizes."""

    class SizeType(models.TextChoices):
        CUT = "cut", "Cut Size (Finished Product)"
        SHEET = "sheet", "Sheet Size (Press Sheet)"
        BOTH = "both", "Cut & Sheet"

    name = models.CharField(max_length=100, unique=True)
    width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        help_text="Width in points (1 pt = 1/72 in)",
    )
    height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        help_text="Height in points",
    )
    size_type = models.CharField(
        max_length=10,
        choices=SizeType.choices,
        default=SizeType.BOTH,
        help_text="Whether this size is used for cut sizes, sheet sizes, or both",
    )
    thumbnail = models.ImageField(
        upload_to="print_sizes/thumbnails/",
        blank=True,
        null=True,
        help_text="Optional preview image for this size (shown in upload UI)",
    )
    canva_template_url = models.URLField(
        max_length=500,
        blank=True,
        help_text="Canva template URL for this print size",
    )
    category = models.ForeignKey(
        "impose.ProductCategory",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_sizes",
        help_text="Group this size under a product category (e.g. Postcards, Business Cards)",
    )
    is_published = models.BooleanField(
        default=True,
        help_text="Published sizes appear on the public Templates page.",
    )
    size = models.ForeignKey(
        "impose.Size",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_sizes",
        help_text="Unified geometry row matching these dimensions (Stage 1 bridge).",
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "Print Size"
        verbose_name_plural = "Print Sizes"

    def __str__(self):
        return self.name

    @property
    def label(self):
        """Human-readable dimensions, e.g. '3.5 × 2 in'."""
        w = round(float(self.width) / POINTS_PER_INCH, 4)
        h = round(float(self.height) / POINTS_PER_INCH, 4)
        return f"{w:g} × {h:g} in"

    @property
    def preview_box(self):
        """(width, height) in px for a shape preview whose longest side is 36px."""
        return shape_preview_box(self.width, self.height)

    @property
    def width_in(self):
        return round(float(self.width) / POINTS_PER_INCH, 4)

    @property
    def height_in(self):
        return round(float(self.height) / POINTS_PER_INCH, 4)

    def clean(self):
        """Refuse dimension changes that would invalidate linked templates."""
        super().clean()
        from .signals import validate_linked_templates_for_size

        validate_linked_templates_for_size(self)


class ImpositionTemplate(models.Model):
    """Defines how pages should be imposed onto a press sheet."""

    name = models.CharField(max_length=100, unique=True)
    product_category = models.ForeignKey(
        "impose.ProductCategory",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Product category from the lookup table (e.g. Bookmarks, Postcards)",
    )
    cut_size = models.ForeignKey(
        "impose.PrintSize",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="templates_cut",
        help_text="Named cut size (finished product dimensions) from the lookup table",
    )
    sheet_size = models.ForeignKey(
        "impose.PrintSize",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="templates_sheet",
        help_text="Named sheet size (press sheet dimensions) from the lookup table",
    )
    # Cut size — the finished (trimmed) product dimensions, excluding bleed
    cut_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Finished cut width in points (1 pt = 1/72 in)",
    )
    cut_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Finished cut height in points",
    )
    sheet_width = models.DecimalField(
        max_digits=8, decimal_places=3, help_text="Points (1 pt = 1/72 in)"
    )
    sheet_height = models.DecimalField(
        max_digits=8, decimal_places=3, help_text="Points"
    )
    bleed = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=0,
        help_text="Bleed in points (uniform, all sides)",
    )
    margin_top = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    margin_right = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    margin_bottom = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    margin_left = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    barcode_x = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Barcode X position in points (left edge of barcode block, from left of sheet)",
    )
    barcode_y = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Barcode Y position in points (bottom edge of barcode block, from bottom of sheet)",
    )
    # DC-646 Code 39 barcode block size defaults: 1.25" × 0.35"
    barcode_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=Decimal("90.0"),  # 1.25" × 72 pt/in = 90 pt
        help_text='Code 39 barcode block width in points (DC-646 default: 90 pt = 1.25")',
    )
    barcode_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=Decimal("25.2"),  # 0.35" × 72 pt/in = 25.2 pt
        help_text='Code 39 barcode block height in points (DC-646 default: 25.2 pt = 0.35")',
    )
    columns = models.PositiveSmallIntegerField(default=1)
    rows = models.PositiveSmallIntegerField(default=1)
    print_barcode = models.BooleanField(
        default=True,
        help_text="Print the barcode overlay on this layout. Uncheck if the barcode position overlaps artwork (the barcode number will still appear in the filename sent to the Fiery).",
    )
    allow_mailmerge = models.BooleanField(
        default=False,
        help_text="Allow this template to be selected when creating a mail merge job.",
    )
    cutter_program = models.ForeignKey(
        "cutter.CutterProgram",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Barcode program to stamp on each sheet when imposing this template.",
    )
    routing_preset = models.ForeignKey(
        "routing.RoutingPreset",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Printer preset to use when routing jobs with this template.",
    )
    # ── Print engine pairing (Stage 1; old fields above stay until Stage 2) ──
    cutter_profile = models.ForeignKey(
        "cutter.CutterProfile",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Geometry-only cutter profile paired with this template.",
    )
    printer_profile = models.ForeignKey(
        "routing.PrinterProfile",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Print settings profile paired with this template.",
    )
    paper_stock = models.ForeignKey(
        "estimates.PaperStock",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Default paper stock for jobs from this template.",
    )
    notes = models.TextField(blank=True)
    is_published = models.BooleanField(
        default=True,
        help_text="Published templates are visible on the public Templates page.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Imposition Template"
        verbose_name_plural = "Imposition Templates"

    def __str__(self):
        return self.name

    # Legacy duplicate fields that are kept in sync from a paired CutterProfile
    # until the Stage 2b retirement migration drops them.
    _CUTTER_SYNC_FIELDS = (
        "cut_width",
        "cut_height",
        "sheet_width",
        "sheet_height",
        "bleed",
        "margin_top",
        "margin_right",
        "margin_bottom",
        "margin_left",
        "columns",
        "rows",
        "barcode_x",
        "barcode_y",
        "barcode_width",
        "barcode_height",
        "print_barcode",
    )

    def save(self, *args, **kwargs):
        """Sync scalar geometry from paired profiles/PrintSize FKs."""
        update_fields = kwargs.get("update_fields")
        profile = self._paired_cutter_profile()
        if update_fields is None:
            self.sync_geometry_from_sizes()
            self._sync_scalars_from_cutter_profile(profile)
        else:
            update_fields = set(update_fields)
            if update_fields & {
                "cut_size",
                "cut_size_id",
                "sheet_size",
                "sheet_size_id",
            }:
                self.sync_geometry_from_sizes()
                update_fields.update(
                    {"cut_width", "cut_height", "sheet_width", "sheet_height"}
                )
            if profile is not None and (
                update_fields
                & {
                    "cutter_profile",
                    "cutter_profile_id",
                    *self._CUTTER_SYNC_FIELDS,
                }
            ):
                self._sync_scalars_from_cutter_profile(profile)
                update_fields.update(self._CUTTER_SYNC_FIELDS)
            kwargs["update_fields"] = list(update_fields)
        super().save(*args, **kwargs)

    def _paired_cutter_profile(self):
        if self.cutter_profile_id is not None:
            return self.cutter_profile
        return self._state.fields_cache.get("cutter_profile")

    def _sync_scalars_from_cutter_profile(self, profile):
        """Mirror paired CutterProfile geometry into legacy duplicate fields."""
        if profile is None:
            return
        if profile.sheet_size_id is not None:
            self.sheet_width = profile.sheet_size.width
            self.sheet_height = profile.sheet_size.height
        if profile.cut_size_id is not None:
            self.cut_width = profile.cut_size.width
            self.cut_height = profile.cut_size.height
        self.bleed = profile.bleed
        self.margin_top = profile.margin_top
        self.margin_right = profile.margin_right
        self.margin_bottom = profile.margin_bottom
        self.margin_left = profile.margin_left
        self.columns = profile.columns
        self.rows = profile.rows
        self.barcode_x = profile.barcode_x
        self.barcode_y = profile.barcode_y
        self.barcode_width = profile.barcode_width
        self.barcode_height = profile.barcode_height
        self.print_barcode = profile.print_barcode

    def _resolved_sizes(self, size_attr, width_attr, height_attr):
        """Return ``(width, height)`` in points for a template dimension.

        A paired CutterProfile is authoritative (Stage 2a).  Otherwise the
        named ``PrintSize`` FK wins, with scalar columns as the legacy fallback
        for templates whose dimensions could not be mapped to a ``PrintSize``
        during the backfill migration.
        """
        profile = self._paired_cutter_profile()
        if profile is not None:
            profile_size = (
                profile.sheet_size if size_attr == "sheet_size" else profile.cut_size
            )
            if profile_size is not None:
                return profile_size.width, profile_size.height
        size = getattr(self, size_attr, None)
        if size is not None:
            return size.width, size.height
        width = getattr(self, width_attr)
        height = getattr(self, height_attr)
        if width is not None and height is not None:
            return width, height
        return None

    @property
    def effective_cut_dims(self):
        """Cut/trim ``(width, height)`` in points from the FK or legacy scalar."""
        return self._resolved_sizes("cut_size", "cut_width", "cut_height")

    @property
    def effective_sheet_dims(self):
        """Press sheet ``(width, height)`` in points from the FK or scalar."""
        return self._resolved_sizes("sheet_size", "sheet_width", "sheet_height")

    @property
    def effective_cut_width(self):
        dims = self.effective_cut_dims
        return dims[0] if dims else None

    @property
    def effective_cut_height(self):
        dims = self.effective_cut_dims
        return dims[1] if dims else None

    @property
    def effective_sheet_width(self):
        dims = self.effective_sheet_dims
        return dims[0] if dims else None

    @property
    def effective_sheet_height(self):
        dims = self.effective_sheet_dims
        return dims[1] if dims else None

    @property
    def default_paper_stock_id(self):
        """Template default stock: explicit default, else paired profile's stock."""
        if self.paper_stock_id is not None:
            return self.paper_stock_id
        if self.printer_profile_id is None:
            return None
        profile = self.printer_profile
        if profile is None or profile.paper_stock_id is None:
            return None
        stock = profile.paper_stock
        if self.cutter_profile is not None and stock is not None:
            if not self.cutter_profile.sheet_matches_paper_stock(stock):
                return None
        return profile.paper_stock_id

    def sync_geometry_from_sizes(self):
        """Mirror the linked ``PrintSize`` dimensions into the scalar columns."""
        if self.cut_size_id is not None:
            cut = (
                PrintSize.objects.filter(pk=self.cut_size_id)
                .only("width", "height")
                .first()
            )
            if cut is not None:
                self.cut_width = cut.width
                self.cut_height = cut.height
        if self.sheet_size_id is not None:
            sheet = (
                PrintSize.objects.filter(pk=self.sheet_size_id)
                .only("width", "height")
                .first()
            )
            if sheet is not None:
                self.sheet_width = sheet.width
                self.sheet_height = sheet.height

    def _to_in(self, pts):
        """Convert stored points value to inches."""
        if pts is None:
            return None
        return round(float(pts) / POINTS_PER_INCH, 4)

    @property
    def cut_width_in(self):
        return self._to_in(self.effective_cut_width)

    @property
    def cut_height_in(self):
        return self._to_in(self.effective_cut_height)

    @property
    def preview_box(self):
        """Shape icon in the same proportions as the finished cut size."""
        if self.cut_size is not None:
            return self.cut_size.preview_box
        cut_dims = self.effective_cut_dims
        if cut_dims:
            return shape_preview_box(*cut_dims)
        sheet_dims = self.effective_sheet_dims
        if sheet_dims:
            return shape_preview_box(*sheet_dims)
        return (36, 36)

    @property
    def picker_label(self):
        """The Size name shown once a category is picked: the cut size, plus notes."""
        if self.cut_size:
            label = self.cut_size.label
        elif self.effective_cut_dims:
            label = self.cut_size_label
        else:
            label = self.name
        return f"{label} - {self.notes}" if self.notes else label

    @property
    def cut_size_label(self):
        """Human-readable cut size, e.g. '3.5 × 2 in'."""
        w = self._to_in(self.effective_cut_width)
        h = self._to_in(self.effective_cut_height)
        if w is not None and h is not None:
            return f"{w:g} × {h:g} in"
        return "—"

    @property
    def sheet_width_in(self):
        return self._to_in(self.effective_sheet_width)

    @property
    def sheet_height_in(self):
        return self._to_in(self.effective_sheet_height)

    @property
    def bleed_in(self):
        return self._to_in(self.bleed)

    @property
    def margin_top_in(self):
        return self._to_in(self.margin_top)

    @property
    def margin_right_in(self):
        return self._to_in(self.margin_right)

    @property
    def margin_bottom_in(self):
        return self._to_in(self.margin_bottom)

    @property
    def margin_left_in(self):
        return self._to_in(self.margin_left)

    @property
    def sheet_size_label(self):
        """Human-readable sheet size, e.g. '12.5 × 19 in'."""
        w = self._to_in(self.effective_sheet_width)
        h = self._to_in(self.effective_sheet_height)
        if w is not None and h is not None:
            return f"{w:g} × {h:g} in"
        return "—"

    def clean(self):
        """Validate that the cut-size grid fits within the sheet dimensions."""
        cut_dims = self.effective_cut_dims
        sheet_dims = self.effective_sheet_dims
        cut_w, cut_h = cut_dims if cut_dims else (None, None)
        sheet_w, sheet_h = sheet_dims if sheet_dims else (None, None)
        errors = {}

        columns, columns_error = _parse_grid_count(self.columns, "columns")
        rows, rows_error = _parse_grid_count(self.rows, "rows")
        if columns_error:
            errors["columns"] = columns_error
        if rows_error:
            errors["rows"] = rows_error
        if sheet_w is not None and float(sheet_w) <= 0:
            errors["sheet_width"] = "Sheet width must be greater than zero."
        if sheet_h is not None and float(sheet_h) <= 0:
            errors["sheet_height"] = "Sheet height must be greater than zero."
        if cut_w is not None and float(cut_w) <= 0:
            errors["cut_width"] = "Cut width must be greater than zero."
        if cut_h is not None and float(cut_h) <= 0:
            errors["cut_height"] = "Cut height must be greater than zero."

        if (
            cut_w is not None
            and cut_h is not None
            and sheet_w is not None
            and sheet_h is not None
        ):
            bleed = float(self.bleed or 0)
            cell_w = float(cut_w) + 2 * bleed
            cell_h = float(cut_h) + 2 * bleed
            sw = float(sheet_w)
            sh = float(sheet_h)
            if columns is not None and columns * cell_w > sw:
                cw_in = round(cell_w / POINTS_PER_INCH, 4)
                sw_in = round(sw / POINTS_PER_INCH, 4)
                errors["columns"] = (
                    f'{columns} column(s) × {cw_in:g}" cell = {columns * cw_in:g}" '
                    f'exceeds sheet width {sw_in:g}"'
                )
            if rows is not None and rows * cell_h > sh:
                ch_in = round(cell_h / POINTS_PER_INCH, 4)
                sh_in = round(sh / POINTS_PER_INCH, 4)
                errors["rows"] = (
                    f'{rows} row(s) × {ch_in:g}" cell = {rows * ch_in:g}" '
                    f'exceeds sheet height {sh_in:g}"'
                )
        pairing_error = self._pairing_validation_error()
        if pairing_error:
            errors["paper_stock"] = pairing_error
        if errors:
            raise ValidationError(errors)

    def _pairing_validation_error(self):
        """Validate paired cutter profile and paper stock share a sheet size."""
        if self.cutter_profile_id is None or self.paper_stock_id is None:
            return None
        profile = self.cutter_profile
        stock = self.paper_stock
        if profile is None or stock is None:
            return None
        if not profile.sheet_matches_paper_stock(stock):
            profile_sheet = (
                profile.sheet_size.label if profile.sheet_size_id else "unknown"
            )
            stock_sheet = stock.sheet_size.label if stock.sheet_size_id else "unknown"
            return (
                f"Cutter profile sheet size ({profile_sheet}) does not match "
                f"paper stock sheet size ({stock_sheet})."
            )
        return None


def _parse_grid_count(value, field_name: str):
    """Return ``(int_or_None, error_or_None)`` for a template grid count."""
    if value is None:
        return (None, None)
    if isinstance(value, bool):
        return (None, f"{field_name.capitalize()} must be an integer.")
    if isinstance(value, str):
        try:
            number = int(value.strip(), 10)
        except ValueError:
            return (None, f"{field_name.capitalize()} must be an integer.")
    else:
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return (None, f"{field_name.capitalize()} must be an integer.")
        if isinstance(value, float | Decimal) and value != number:
            return (None, f"{field_name.capitalize()} must be an integer.")
    if number < 1:
        return (None, f"{field_name.capitalize()} must be at least 1.")
    return (number, None)
