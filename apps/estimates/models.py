from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse


def parse_catalog_dimension(dimension) -> tuple[Decimal, Decimal] | None:
    """Parse a Fiery catalog ``Dimension`` string into canonical point dims.

    Catalog dimensions are in points, but their orientation is not guaranteed.
    PaperStock stores the press sheet as a canonical, orientation-normalized
    ``(short_edge, long_edge)`` pair so pairing with cutter profiles is
    consistent with the rest of the engine.
    """
    parts = str(dimension or "").replace(",", " ").split()
    if len(parts) < 2:
        return None
    try:
        width = Decimal(parts[0])
        height = Decimal(parts[1])
    except Exception:
        return None
    if width <= 0 or height <= 0:
        return None
    low, high = sorted((width, height))
    quantum = Decimal("0.001")
    return low.quantize(quantum), high.quantize(quantum)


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
    fiery_ppd_settings = models.JSONField(
        default=dict,
        blank=True,
        help_text="Raw Fiery paper catalog ppd_settings for the linked entry.",
    )
    fiery_synced_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the press identity fields were last synced.",
    )
    needs_manual_mapping = models.BooleanField(
        default=False,
        help_text=(
            "Catalog sync could not link this stock; choose a Fiery catalog "
            "entry in admin before activating it."
        ),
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
        constraints = [
            models.CheckConstraint(
                condition=models.Q(active=False) | ~models.Q(fiery_pcmid=""),
                name="paperstock_active_requires_fiery_pcmid",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.key})"

    def save(self, *args, **kwargs):
        # Catalog-populated dimensions are authoritative: when a linked stock
        # has a Fiery catalog Dimension, keep sheet_width/sheet_height in sync
        # with it so cutter-profile pairing always uses the real press size.
        if self.fiery_dimension:
            dims = parse_catalog_dimension(self.fiery_dimension)
            if dims is not None:
                width, height = dims
                if (self.sheet_width, self.sheet_height) != (width, height):
                    self.sheet_width = width
                    self.sheet_height = height
                    update_fields = kwargs.get("update_fields")
                    if update_fields is not None:
                        fields = set(update_fields)
                        fields.update({"sheet_width", "sheet_height"})
                        kwargs["update_fields"] = list(fields)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.price_per_m is not None and self.price_per_m < 0:
            raise ValidationError({"price_per_m": "Price cannot be negative."})
        has_pcmid = bool((self.fiery_pcmid or "").strip())
        if self.active and not has_pcmid:
            raise ValidationError(
                {
                    "fiery_pcmid": (
                        "Active paper stocks must be linked to a Fiery paper "
                        "catalog entry (pcmid). Choose a catalog entry in the "
                        "Fiery catalog lookup."
                    )
                }
            )
        has_sheet = self.sheet_width is not None and self.sheet_height is not None
        if self.kind == self.Kind.SHEET and not has_sheet:
            raise ValidationError(
                {"sheet_width": "Sheet stocks need a sheet size in points."}
            )
        if self.kind == self.Kind.ENVELOPE and has_sheet:
            catalog_dims = parse_catalog_dimension(self.fiery_dimension)
            if not has_pcmid or catalog_dims is None:
                raise ValidationError(
                    {
                        "sheet_width": (
                            "Envelope stocks should not have a press sheet size "
                            "unless populated from a linked Fiery catalog entry."
                        )
                    }
                )
            current = sorted((float(self.sheet_width), float(self.sheet_height)))
            expected = sorted((float(catalog_dims[0]), float(catalog_dims[1])))
            if any(abs(a - b) > 1.0 for a, b in zip(current, expected, strict=True)):
                raise ValidationError(
                    {
                        "sheet_width": (
                            "Envelope sheet dimensions must match the linked "
                            "Fiery catalog dimension."
                        )
                    }
                )
        if has_sheet and has_pcmid and self.fiery_dimension:
            catalog_dims = parse_catalog_dimension(self.fiery_dimension)
            if catalog_dims is not None:
                current = sorted((float(self.sheet_width), float(self.sheet_height)))
                expected = sorted((float(catalog_dims[0]), float(catalog_dims[1])))
                if any(
                    abs(a - b) > 1.0 for a, b in zip(current, expected, strict=True)
                ):
                    raise ValidationError(
                        {
                            "sheet_width": (
                                "Sheet dimensions must match the linked Fiery "
                                "catalog dimension."
                            )
                        }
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
        if self.fiery_pcmid and self.active:
            return "Synced"
        if self.fiery_pcmid:
            return "Linked (inactive)"
        if self.needs_manual_mapping:
            return "Needs manual mapping"
        if not self.active:
            return "Inactive"
        if self.fiery_synced_at is None:
            return "Not synced"
        return "No catalog match"
