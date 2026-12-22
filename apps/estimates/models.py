from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse


class Estimate(models.Model):
    """A saved in-house print quote. Lines are priced again from current rates."""

    title = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    ministry = models.CharField(max_length=200, blank=True)
    gl_number = models.CharField(max_length=50, blank=True)
    account_name = models.CharField(max_length=200, blank=True)
    lines = models.JSONField(default=list)
    result = models.JSONField(default=dict, blank=True)
    total = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    per_piece = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True
    )
    paper_unknown = models.BooleanField(default=False)
    paper_stock = models.ForeignKey(
        "estimates.PaperStock",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="estimates",
        help_text="Primary resolved PaperStock for this estimate (nullable snapshot link).",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_estimates",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "Estimate"
        verbose_name_plural = "Estimates"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("estimates:edit", args=[self.pk])


class PaperStock(models.Model):
    """Single paper identity: local pricing plus read-only Fiery catalog attrs.

    ``key`` keeps the stable stock keys used by saved estimate lines so they
    keep resolving after the legacy hardcoded list was retired. Pricing fields are local data and
    are never overwritten by the Fiery paper catalog sync.
    """

    class Kind(models.TextChoices):
        SHEET = "sheet", "Sheet"
        ENVELOPE = "envelope", "Envelope"

    class Duplex(models.TextChoices):
        AUTO = "auto", "Printer default"
        SIMPLEX = "simplex", "Simplex (one-sided)"
        DUPLEX_LONG = "duplex_long", "Duplex (long edge)"
        DUPLEX_SHORT = "duplex_short", "Duplex (short edge)"

    class ColorMode(models.TextChoices):
        AUTO = "auto", "Printer default"
        COLOR = "color", "Color"
        BW = "bw", "Black & White"

    key = models.CharField(
        max_length=100,
        unique=True,
        help_text="Stable stock key/slug used by saved estimate lines.",
    )
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.SHEET)
    active = models.BooleanField(default=True)
    # ── Press sheet dimensions (points) ────────────────────────────────────
    # Authoritative since the Size drop (lane G slice D); backfilled from the
    # retired sheet_size FK by estimates 0005. Envelopes leave these blank.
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

    # ── Print preset (folded from the retired PrinterProfile) ───────────────
    # Values were copied from the PrinterProfile whose paper_stock FK pointed
    # at this stock (debug Print-to-PDF profiles were ignored). The
    # PrinterProfile table is dropped (lane G slice E); these columns are now
    # the authoritative print settings for the stock.
    duplex = models.CharField(
        max_length=20, choices=Duplex.choices, default=Duplex.AUTO
    )
    color_mode = models.CharField(
        max_length=10, choices=ColorMode.choices, default=ColorMode.AUTO
    )
    finishing = models.CharField(
        max_length=255,
        blank=True,
        help_text="Finishing summary (e.g. trim, saddle-stitch).",
    )
    fiery_options = models.JSONField(
        default=dict,
        blank=True,
        help_text="Fiery PPD options sent as attributes (e.g. {'EFMediaType': 'CoatedMatteOffset'})",
    )
    extra_lpr_options = models.TextField(
        blank=True, help_text="Additional raw -o key=value options, one per line"
    )
    fiery_preset_id = models.CharField(
        max_length=100,
        blank=True,
        help_text="Optional Fiery server preset id to apply on submit.",
    )
    printer_queue = models.CharField(
        max_length=200,
        default="fiery_hold",
        help_text="CUPS/LPD queue name or IPP URI for the CUPS transport.",
    )
    hold = models.BooleanField(
        default=True,
        help_text="Submit to the Fiery Hold queue (required by the API transport).",
    )

    # ── Fiery press identity (read-only, synced from papercatalog) ─────────
    fiery_pcmid = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
        help_text="Fiery Paper Catalog media id (pcmid).",
    )
    fiery_catalog_name = models.CharField(
        max_length=255,
        blank=True,
        help_text="Catalog entry name from the Fiery paper catalog.",
    )
    fiery_media_type = models.CharField(
        max_length=100,
        blank=True,
        help_text="Fiery media type PPD value (e.g. CoatedMatteOffset).",
    )
    fiery_media_weight = models.CharField(
        max_length=50,
        blank=True,
        help_text="Fiery media weight bucket (e.g. 136_176).",
    )
    fiery_weight_gsm = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Catalog weight in gsm.",
    )
    fiery_media_color = models.CharField(
        max_length=100,
        blank=True,
        help_text="Fiery media color PPD value.",
    )
    fiery_print_size = models.CharField(
        max_length=100,
        blank=True,
        help_text="Fiery print size PPD value (e.g. 13x19, Letter).",
    )
    fiery_dimension = models.CharField(
        max_length=100,
        blank=True,
        help_text="Catalog dimension string in points (e.g. '936.0 1368.0').",
    )
    fiery_synced_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the press identity fields were last synced.",
    )

    # ── Local pricing (never touched by catalog sync) ──────────────────────
    cmp_item = models.CharField(max_length=100, blank=True)
    carton = models.PositiveIntegerField(null=True, blank=True)
    price_per_m = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="Price per 1,000",
        help_text="Local CMP carton price per 1,000 sheets/pieces. Leave blank when unknown.",
    )
    core = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Paper Stock"
        verbose_name_plural = "Paper Stocks"

    def __str__(self):
        return f"{self.name} ({self.key})"

    def clean(self):
        super().clean()
        if self.price_per_m is not None and self.price_per_m < 0:
            raise ValidationError({"price_per_m": "Price cannot be negative."})
        has_sheet = self.sheet_width is not None and self.sheet_height is not None
        if self.kind == self.Kind.SHEET and not has_sheet:
            raise ValidationError(
                {"sheet_width": "Sheet stocks need a sheet size in points."}
            )
        if self.kind == self.Kind.ENVELOPE and has_sheet:
            raise ValidationError(
                {"sheet_width": "Envelope stocks should not have a press sheet size."}
            )

    @property
    def slug(self):
        return self.key

    @property
    def price_per_sheet(self) -> Decimal | None:
        if self.price_per_m is None:
            return None
        return self.price_per_m / Decimal(1000)

    @property
    def is_cover(self) -> bool:
        return "cover" in self.name.lower()

    @property
    def sheet_width_pt(self):
        return self.sheet_width

    @property
    def sheet_height_pt(self):
        return self.sheet_height

    @property
    def sheet_size_label(self):
        if self.sheet_width is None or self.sheet_height is None:
            return "—"
        from apps.impose.options import dims_label

        return dims_label(self.sheet_width, self.sheet_height)

    @property
    def sync_status(self) -> str:
        """Human-readable catalog sync state for admin."""
        if not self.active:
            return "Inactive"
        if self.fiery_pcmid:
            return "Synced"
        if self.fiery_synced_at is None:
            return "Not synced"
        return "No catalog match"
