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
    """One row per final (cut) size — the sellable product identity.

    The Option A print structure: a Product's sellable options are the
    active CutterProfiles whose cut dimensions equal ``final_width`` /
    ``final_height``, paired with the active PaperStocks whose sheet
    dimensions equal the cutter profile's sheet size (see
    ``apps/impose/options.py``).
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
