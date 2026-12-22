from django.db import models


class RoutingPreset(models.Model):
    """Named set of printer options for routing a job to Fiery."""

    name = models.CharField(max_length=100, unique=True)
    printer_queue = models.CharField(
        max_length=200,
        default="fiery",
        help_text=(
            "CUPS/LPD queue name or IPP URI. Used only by the CUPS transport; "
            "the Fiery API transport always submits to the Hold queue."
        ),
    )
    copies = models.PositiveSmallIntegerField(default=1)
    fiery_options = models.JSONField(
        default=dict,
        blank=True,
        help_text="Fiery PPD options sent as -o key=value pairs (e.g. {'EFMediaType': 'Plain'})",
    )
    extra_lpr_options = models.TextField(
        blank=True, help_text="Additional raw -o key=value options, one per line"
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Routing Preset"
        verbose_name_plural = "Routing Presets"

    def __str__(self):
        return self.name


class PrinterProfile(models.Model):
    """How to print on a PaperStock (replaces RoutingPreset conceptually).

    Media identity lives on the linked ``PaperStock`` (pcmid + catalog attrs);
    print settings, Fiery options, Hold/queue behaviour, and default copies
    live here. No geometry is stored on this model.
    """

    class Duplex(models.TextChoices):
        AUTO = "auto", "Printer default"
        SIMPLEX = "simplex", "Simplex (one-sided)"
        DUPLEX_LONG = "duplex_long", "Duplex (long edge)"
        DUPLEX_SHORT = "duplex_short", "Duplex (short edge)"

    class ColorMode(models.TextChoices):
        AUTO = "auto", "Printer default"
        COLOR = "color", "Color"
        BW = "bw", "Black & White"

    name = models.CharField(max_length=100, unique=True)
    active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    paper_stock = models.ForeignKey(
        "estimates.PaperStock",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="printer_profiles",
        help_text="Paper stock whose Fiery media identity (pcmid/catalog attrs) is used.",
    )
    copies = models.PositiveSmallIntegerField(default=1)
    duplex = models.CharField(
        max_length=20, choices=Duplex.choices, default=Duplex.AUTO
    )
    color_mode = models.CharField(
        max_length=10, choices=ColorMode.choices, default=ColorMode.AUTO
    )
    finishing = models.CharField(
        max_length=255,
        blank=True,
        help_text=(
            "Finishing summary (e.g. trim, saddle-stitch). Detailed Fiery "
            "finishing options live in Fiery options."
        ),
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
    # Stage 1 bridge to the legacy RoutingPreset row (retired in Stage 2).
    legacy_routing_preset = models.ForeignKey(
        RoutingPreset,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="printer_profiles",
        help_text="Legacy RoutingPreset this profile was backfilled from.",
    )
    needs_review = models.BooleanField(
        default=False,
        help_text="Backfill could not resolve an unambiguous paper stock or mapping.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Printer Profile"
        verbose_name_plural = "Printer Profiles"

    def __str__(self):
        return self.name
