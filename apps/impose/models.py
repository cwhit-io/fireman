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
    """Unified width/height in points shared by stocks, cutters, and templates.

    A ``Size`` is the single geometry identity for a press sheet or finished
    cut size. Presentation metadata moved from the retired ``PrintSize`` table
    lives here too, so the public Templates page and admin no longer need a
    separate geometry table.
    """

    class SizeType(models.TextChoices):
        CUT = "cut", "Cut Size (Finished Product)"
        SHEET = "sheet", "Sheet Size (Press Sheet)"
        BOTH = "both", "Cut & Sheet"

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
        related_name="sizes",
        help_text="Group this size under a product category (e.g. Postcards, Business Cards)",
    )
    is_published = models.BooleanField(
        default=True,
        help_text="Published sizes appear on the public Templates page.",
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

    def clean(self):
        """Refuse dimension changes that would invalidate linked geometry."""
        super().clean()
        from .signals import validate_linked_geometry_for_size

        validate_linked_geometry_for_size(self)


class Product(models.Model):
    """One row per final (cut) size — the sellable product identity (Stage 1).

    Additive foundation for the Option A refactor: derived options pair this
    product with active CutterProfiles whose cut dimensions equal
    ``final_width``/``final_height``, paired with active PaperStocks whose
    sheet dimensions equal the cutter profile's sheet size (see
    ``apps/impose/options.py``). Existing Size/ImpositionTemplate pairings keep
    working unchanged until the cutover lane retires them.
    """

    name = models.CharField(max_length=100)
    final_width = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        help_text="Finished (cut) width in points (1 pt = 1/72 in)",
    )
    final_height = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        help_text="Finished (cut) height in points",
    )
    category = models.ForeignKey(
        "impose.ProductCategory",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="products",
        help_text="Product category (existing ProductCategory lookup, labelled Category later).",
    )
    thumbnail = models.ImageField(
        upload_to="products/thumbnails/",
        blank=True,
        null=True,
        help_text="Optional preview image (copied from the matching Size at backfill).",
    )
    canva_template_url = models.URLField(
        max_length=500,
        blank=True,
        help_text="Canva template URL for this product.",
    )
    is_published = models.BooleanField(
        default=True,
        help_text="Published products appear on the public Templates page.",
    )
    is_active = models.BooleanField(default=True)
    allow_mailmerge = models.BooleanField(
        default=False,
        help_text="Allow this product's derived options in the mail-merge picker.",
    )
    notes = models.TextField(blank=True)
    default_cutter_profile = models.ForeignKey(
        "cutter.CutterProfile",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="default_for_products",
        help_text="Optional default cutter profile for this product's derived options.",
    )
    default_paper_stock = models.ForeignKey(
        "estimates.PaperStock",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="default_for_products",
        help_text="Optional default paper stock for this product's derived options.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["final_width", "final_height"]
        verbose_name = "Product"
        verbose_name_plural = "Products"
        constraints = [
            models.UniqueConstraint(
                fields=["final_width", "final_height"],
                name="impose_product_unique_final_size",
            )
        ]

    def __str__(self):
        return self.name

    @property
    def label(self):
        """Human-readable final dimensions, e.g. '3.5 × 2 in'."""
        w = round(float(self.final_width) / POINTS_PER_INCH, 4)
        h = round(float(self.final_height) / POINTS_PER_INCH, 4)
        return f"{w:g} × {h:g} in"

    @property
    def width_in(self):
        return round(float(self.final_width) / POINTS_PER_INCH, 4)

    @property
    def height_in(self):
        return round(float(self.final_height) / POINTS_PER_INCH, 4)

    @property
    def preview_box(self):
        return shape_preview_box(self.final_width, self.final_height)


class ImpositionTemplate(models.Model):
    """Pairs cutter geometry with print/media settings for a product layout."""

    name = models.CharField(max_length=100, unique=True)
    product_category = models.ForeignKey(
        "impose.ProductCategory",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="imposition_templates",
        help_text="Product category from the lookup table (e.g. Bookmarks, Postcards)",
    )
    allow_mailmerge = models.BooleanField(
        default=False,
        help_text="Allow this template to be selected when creating a mail merge job.",
    )
    # ── Print engine pairing (Stage 2b authoritative structure) ────────────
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

    # ── Geometry helpers (read from the paired CutterProfile) ──────────────

    @property
    def cut_size(self):
        profile = self.cutter_profile if self.cutter_profile_id else None
        return profile.cut_size if profile is not None and profile.cut_size_id else None

    @property
    def sheet_size(self):
        profile = self.cutter_profile if self.cutter_profile_id else None
        return (
            profile.sheet_size
            if profile is not None and profile.sheet_size_id
            else None
        )

    @property
    def columns(self):
        profile = self.cutter_profile if self.cutter_profile_id else None
        return profile.columns if profile is not None else 1

    @property
    def rows(self):
        profile = self.cutter_profile if self.cutter_profile_id else None
        return profile.rows if profile is not None else 1

    @property
    def effective_cut_dims(self):
        """Cut/trim ``(width, height)`` in points from the paired profile."""
        profile = self.cutter_profile if self.cutter_profile_id else None
        if profile is not None:
            return profile.effective_cut_dims
        return None

    @property
    def effective_sheet_dims(self):
        """Press sheet ``(width, height)`` in points from the paired profile."""
        profile = self.cutter_profile if self.cutter_profile_id else None
        if profile is not None:
            return profile.effective_sheet_dims
        return None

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

    def _to_in(self, pts):
        """Convert stored points value to inches."""
        if pts is None:
            return None
        return round(float(pts) / POINTS_PER_INCH, 4)

    @property
    def preview_box(self):
        """Shape icon in the same proportions as the finished cut size."""
        cut_size = self.cut_size
        if cut_size is not None:
            return cut_size.preview_box
        cut_dims = self.effective_cut_dims
        if cut_dims:
            return shape_preview_box(*cut_dims)
        sheet_dims = self.effective_sheet_dims
        if sheet_dims:
            return shape_preview_box(*sheet_dims)
        return (36, 36)

    @property
    def picker_label(self):
        """The size shown once a category is picked: the cut size, plus notes."""
        if self.effective_cut_dims:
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
    def bleed_in(self):
        profile = self.cutter_profile if self.cutter_profile_id else None
        return self._to_in(profile.bleed if profile is not None else None)

    @property
    def sheet_size_label(self):
        """Human-readable sheet size, e.g. '12.5 × 19 in'."""
        w = self._to_in(self.effective_sheet_width)
        h = self._to_in(self.effective_sheet_height)
        if w is not None and h is not None:
            return f"{w:g} × {h:g} in"
        return "—"

    def _pairing_validation_error(self):
        """Validate paired cutter profile and paper stock share a sheet size."""
        if self.cutter_profile_id is None:
            return None
        profile = self.cutter_profile
        if profile is None:
            return None
        stocks = []
        if self.paper_stock_id is not None and self.paper_stock is not None:
            stocks.append(("paper_stock", self.paper_stock))
        if (
            self.printer_profile_id is not None
            and self.printer_profile is not None
            and self.printer_profile.paper_stock_id is not None
            and self.printer_profile.paper_stock is not None
        ):
            stocks.append(("printer_profile", self.printer_profile.paper_stock))
        for field_name, stock in stocks:
            if not profile.sheet_matches_paper_stock(stock):
                profile_sheet = (
                    profile.sheet_size.label if profile.sheet_size_id else "unknown"
                )
                stock_sheet = (
                    stock.sheet_size.label if stock.sheet_size_id else "unknown"
                )
                return field_name, (
                    f"Cutter profile sheet size ({profile_sheet}) does not match "
                    f"paper stock sheet size ({stock_sheet})."
                )
        return None

    def clean(self):
        """Validate paired profiles/stocks agree on the press sheet size."""
        super().clean()
        result = self._pairing_validation_error()
        if result is not None:
            field_name, message = result
            raise ValidationError({field_name: message})
