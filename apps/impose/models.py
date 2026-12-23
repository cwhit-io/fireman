from django.db import models
from django.db.models.functions import Greatest, Least

POINTS_PER_INCH = 72.0


def _format_inches(value: float) -> str:
    """Format inches rounded to 2 decimals, trailing zeros stripped."""
    return f"{value:.2f}".rstrip("0").rstrip(".")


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


class ProductQuerySet(models.QuerySet):
    def in_size_order(self, *prefix):
        """Order smallest to biggest by orientation-normalized cut size.

        Products can be stored in either orientation (e.g. 3.5x5 as
        360x252 or 252x360), so sort by the short side then the long side.
        ``prefix`` fields (e.g. ``"category__name"``) sort first.
        """
        return self.order_by(
            *prefix,
            Least("final_width", "final_height"),
            Greatest("final_width", "final_height"),
            "pk",
        )


class Product(models.Model):
    """One row per sellable product.

    Several products can share a final (cut) size — e.g. an 8.5 × 11 in
    postcard and an 8.5 × 11 in flyer — each with its own default cutter
    profile.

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
        help_text="Optional preview image.",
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
    is_featured = models.BooleanField(
        default=False,
        help_text="Featured products are highlighted at the top of the product selector.",
    )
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
    fiery_options = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Optional Fiery PPD attributes forced for this product "
            "(e.g. EFStapler, EFPunchEdge, EFPunchHoleType). Overrides "
            "PaperStock defaults when resolving JobSpec and submitting to Fiery."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["final_width", "final_height"]
        verbose_name = "Product"
        verbose_name_plural = "Products"

    def __str__(self):
        return self.name

    @property
    def label(self):
        """Human-readable final dimensions, short side first, e.g. '2 × 3.5 in'.

        Rounded to 2 decimals with trailing zeros stripped so Am646 mm
        conversions display as intended inches (17.252 → '17.25').
        """
        short, long_ = sorted((float(self.final_width), float(self.final_height)))
        return (
            f"{_format_inches(short / POINTS_PER_INCH)}"
            f" × {_format_inches(long_ / POINTS_PER_INCH)} in"
        )

    @property
    def width_in(self):
        return round(float(self.final_width) / POINTS_PER_INCH, 4)

    @property
    def height_in(self):
        return round(float(self.final_height) / POINTS_PER_INCH, 4)

    @property
    def preview_box(self):
        return shape_preview_box(self.final_width, self.final_height)
