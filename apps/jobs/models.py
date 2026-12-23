import uuid

from django.conf import settings
from django.db import models


class PrintJob(models.Model):
    """Represents a single print job from intake to delivery."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        IMPOSED = "imposed", "Imposed"
        ROUTING = "routing", "Routing"
        SENT = "sent", "Sent to printer"
        PRINTED = "printed", "Printed"
        ERROR = "error", "Error"

    class JobType(models.TextChoices):
        BUSINESS_CARD = "business_card", "Business Card"
        POSTCARD = "postcard", "Postcard"
        RACK_CARD = "rack_card", "Rack Card"
        FLYER = "flyer", "Flyer"
        BROCHURE = "brochure", "Brochure / Booklet"
        ENVELOPE = "envelope", "Envelope"
        STICKER = "sticker", "Sticker / Label"
        OTHER = "other", "Other"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255, blank=True)
    file = models.FileField(upload_to="jobs/originals/")
    imposed_file = models.FileField(upload_to="jobs/imposed/", blank=True, null=True)
    thumbnail = models.ImageField(
        upload_to="jobs/thumbnails/",
        blank=True,
        null=True,
        help_text="Small JPEG of the first page, used in the job list.",
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    page_count = models.PositiveIntegerField(null=True, blank=True)
    page_width = models.DecimalField(
        max_digits=8, decimal_places=3, null=True, blank=True, help_text="Points"
    )
    page_height = models.DecimalField(
        max_digits=8, decimal_places=3, null=True, blank=True, help_text="Points"
    )
    product_type = models.CharField(max_length=100, blank=True, choices=JobType.choices)
    is_double_sided = models.BooleanField(
        default=False,
        help_text="Print on both sides of the sheet (duplex)",
    )
    pages_are_unique = models.BooleanField(
        default=True,
        help_text="Each page has unique content; uncheck for step-and-repeat / stack-cut (Duplo)",
    )

    class FitMode(models.TextChoices):
        STRETCH = "stretch", "Stretch to fill bleed"
        COVER = "cover", "Scale to fill bleed"
        CENTER = "center", "Center"

    fit_mode = models.CharField(
        max_length=10,
        choices=FitMode.choices,
        default=FitMode.STRETCH,
        help_text=(
            "How artwork fills each slot: 'stretch' stretches X/Y to fill bleed; "
            "'cover' scales proportionally to fill bleed; 'center' places at 1:1 "
            "centred. All modes mask artwork to slot bounds."
        ),
    )
    is_saved = models.BooleanField(
        default=False,
        help_text="Mark this job to keep it beyond the 30-day auto-cleanup window.",
    )
    is_global = models.BooleanField(
        default=False,
        help_text="Saved job visible to all users (admin-controlled). Only applies when is_saved=True.",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_jobs",
        help_text="User who uploaded this job.",
    )
    # --- Printer confirmation (filled in by apps.routing.reconcile) -------
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When fireman handed the job to CUPS/the printer.",
    )
    printer_job_name = models.CharField(
        max_length=500,
        blank=True,
        help_text="Job title sent to the printer; used to match the printer's job list.",
    )
    fiery_job_id = models.CharField(max_length=100, blank=True, db_index=True)
    printer_job_id = models.IntegerField(
        null=True,
        blank=True,
        help_text="IPP job-id reported by the printer once matched.",
    )
    printer_state = models.CharField(
        max_length=20,
        blank=True,
        help_text="Last IPP job-state seen for this job (e.g. processing, completed, aborted).",
    )
    printer_reasons = models.CharField(max_length=500, blank=True)
    printed_at = models.DateTimeField(null=True, blank=True)
    impressions = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Sides printed, as counted by the printer.",
    )
    notes = models.TextField(blank=True)
    error_message = models.TextField(blank=True)
    paper_stock = models.ForeignKey(
        "estimates.PaperStock",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_jobs",
        help_text="Paper stock selected for/override on this job (defaults to template/profile).",
    )
    # ── Option A product fields ────────────────────────────────────────────
    product = models.ForeignKey(
        "impose.Product",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_jobs",
        help_text="Product (final cut size) this job belongs to (Option A).",
    )
    cutter_profile = models.ForeignKey(
        "cutter.CutterProfile",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_jobs",
        help_text="Cutter profile chosen for this job (derived-option geometry).",
    )
    uses_product_option = models.BooleanField(
        default=False,
        help_text=(
            "True when this job was created from a derived product option "
            "(product + cutter profile + paper stock via "
            "apps.impose.options.resolve_product_job_spec)."
        ),
    )
    product_option_label = models.CharField(
        max_length=512,
        blank=True,
        help_text="Snapshot of the derived option label chosen at upload time.",
    )
    job_spec = models.JSONField(
        default=dict,
        blank=True,
        help_text="Immutable resolved JobSpec snapshot used for impose/send/resend.",
    )
    # ── Preflight results ─────────────────────────────────────────────────
    preflight_status = models.CharField(
        max_length=10,
        blank=True,
        help_text="ok / warn / error, or empty if not yet run.",
    )
    preflight_rules_triggered = models.JSONField(
        default=list,
        blank=True,
        help_text="List of rule IDs that fired (e.g. ['R3', 'R8']).",
    )
    preflight_messages = models.JSONField(
        default=list,
        blank=True,
        help_text="User-facing Ember messages for each triggered rule.",
    )
    preflight_images = models.JSONField(
        default=list,
        blank=True,
        help_text="List of image filenames associated with each preflight message.",
    )
    preflight_notes = models.JSONField(
        default=list,
        blank=True,
        help_text="Internal/operator-facing notes from preflight.",
    )
    preflight_acknowledged = models.BooleanField(
        default=False,
        help_text="Operator has reviewed and dismissed the preflight modal.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Print Job"
        verbose_name_plural = "Print Jobs"

    def __str__(self):
        return self.name or str(self.id)

    def _spec_geometry(self):
        spec = self.job_spec if isinstance(self.job_spec, dict) else {}
        geometry = spec.get("geometry") if isinstance(spec, dict) else None
        return geometry if isinstance(geometry, dict) else None

    def _spec_media(self):
        spec = self.job_spec if isinstance(self.job_spec, dict) else {}
        media = spec.get("media") if isinstance(spec, dict) else None
        return media if isinstance(media, dict) else None

    def _spec_print(self):
        spec = self.job_spec if isinstance(self.job_spec, dict) else {}
        print_block = spec.get("print") if isinstance(spec, dict) else None
        return print_block if isinstance(print_block, dict) else None

    @property
    def has_imposition_source(self) -> bool:
        """Whether this job can resolve press geometry for preflight/impose.

        True when the job has a product paired with either a CutterProfile or
        (for no-cutter / sheet-only products) a PaperStock.
        """
        return bool(self.product_id and (self.cutter_profile_id or self.paper_stock_id))

    @property
    def effective_cutter_profile(self):
        if self.cutter_profile_id:
            return self.cutter_profile
        return None

    @property
    def cutter_duplo_code(self) -> str:
        geometry = self._spec_geometry()
        if geometry is not None:
            code = str(geometry.get("duplo_code") or "")
            if code:
                return code
        profile = self.effective_cutter_profile
        if profile is not None:
            return str(profile.duplo_code or "")
        return ""

    @property
    def prints_barcode(self) -> bool:
        """True when imposition will actually stamp a compliant barcode.

        Reflects both the profile/JobSpec print_barcode setting, a valid
        3-digit job number, and a Duplo-compliant placement (stored override
        or auto placement clear of cell trim/artwork). When False, the job
        detail view shows the manual Duplo task number instead.
        """
        from apps.impose.barcode import (
            encode_job_number,
            resolve_geometry_barcode_placement,
        )

        geometry = self._spec_geometry()
        enabled = True
        if geometry is not None and "print_barcode" in geometry:
            enabled = bool(geometry.get("print_barcode"))
        else:
            profile = self.effective_cutter_profile
            if profile is not None:
                enabled = bool(profile.print_barcode)
        if not enabled:
            return False
        if encode_job_number(self.cutter_duplo_code) is None:
            return False
        if geometry is not None:
            try:
                from apps.impose.jobspec import GeometrySpec

                geo = GeometrySpec.from_dict(geometry)
                placement = resolve_geometry_barcode_placement(
                    geo, geo.barcode_x, geo.barcode_y
                )
                if placement.available or geo.cells:
                    return placement.available
            except Exception:
                pass
        profile = self.effective_cutter_profile
        if profile is not None:
            try:
                from apps.impose.jobspec import resolve_profile_geometry

                geo, _warnings = resolve_profile_geometry(
                    profile, validate_fit=False, warn=False
                )
                placement = resolve_geometry_barcode_placement(
                    geo, geo.barcode_x, geo.barcode_y
                )
                return placement.available
            except Exception:
                return bool(profile.print_barcode)
        return True

    @property
    def has_cutter(self) -> bool:
        return self.effective_cutter_profile is not None or bool(self.cutter_duplo_code)

    @property
    def product_display_name(self) -> str:
        """Product name with its final size label, e.g. 'Business Card (3.5 × 2 in)'."""
        if self.product_id and self.product is not None:
            name = str(self.product.name)
            label = str(self.product.label)
            # Products are often named after their size already; do not repeat it.
            if label and label not in name:
                return f"{name} ({label})"
            return name
        return ""

    @property
    def option_display_label(self) -> str:
        """Derived option label: upload-time snapshot first, else rebuilt from FKs."""
        if self.product_option_label:
            return self.product_option_label
        profile = self.cutter_profile if self.cutter_profile_id else None
        stock = self.paper_stock if self.paper_stock_id else None
        if profile is not None and stock is not None:
            return f"{profile.name} — {stock.name}"
        if profile is not None:
            return profile.name
        return ""

    @property
    def printer_display_name(self) -> str:
        """Print preset name from the JobSpec snapshot (the stock's preset)."""
        print_block = self._spec_print()
        if print_block is not None:
            name = str(print_block.get("printer_profile_name") or "").strip()
            if name:
                return name
        return ""

    @property
    def has_printer_target(self) -> bool:
        print_block = self._spec_print()
        if print_block is not None and print_block.get("source") in (
            "printer_profile",  # pre-drop snapshots
            "paper_stock",
        ):
            return True
        return bool(self.printer_display_name)

    @property
    def paper_stock_display(self) -> str:
        media = self._spec_media()
        if media is not None:
            name = str(media.get("paper_stock_name") or "").strip()
            if name:
                return name
        if self.paper_stock_id and self.paper_stock is not None:
            return self.paper_stock.name
        return ""

    @property
    def sheet_size_display(self) -> str:
        geometry = self._spec_geometry()
        if geometry is not None:
            width = geometry.get("sheet_width")
            height = geometry.get("sheet_height")
            if width and height:
                w = round(float(width) / 72.0, 4)
                h = round(float(height) / 72.0, 4)
                return f"{w:g} × {h:g} in"
        profile = self.effective_cutter_profile
        if profile is not None:
            from apps.impose.options import cutter_sheet_dims, dims_label

            dims = cutter_sheet_dims(profile)
            if dims is not None:
                return dims_label(*dims)
        return "—"

    @property
    def printer_status(self) -> tuple[str, str]:
        """
        What the printer has told us about this job, as ``(level, message)``.

        ``level`` is one of ``success``, ``error``, ``info``, ``warning``, or
        ``""`` when there is nothing to say.
        """
        from datetime import timedelta

        from django.utils import timezone

        if self.status == self.Status.PRINTED:
            when = self.printed_at or self.sent_at
            text = "Printed on the Fiery"
            if when:
                text += f" at {timezone.localtime(when):%b %d, %I:%M %p}"
            if self.impressions is not None:
                text += f" — {self.impressions} impression{'s' if self.impressions != 1 else ''}"
            return ("success", text + ".")
        if self.status == self.Status.ERROR:
            return (
                "error",
                self.error_message or "The printer did not print this job.",
            )
        if self.status == self.Status.SENT and self.sent_at:
            if self.printer_job_id:
                return ("info", "Sent to the printer. Printing in progress.")
            if timezone.now() - self.sent_at > timedelta(minutes=30):
                return (
                    "warning",
                    "Sent to the printer, but the printer has not confirmed it printed. "
                    "Check the printer before resending.",
                )
            return ("info", "Sent to the printer. Waiting for the printer to confirm.")
        return ("", "")

    @property
    def page_size_label(self):
        """Human-readable page size, e.g. '8.5 × 11 in'."""
        if self.page_width and self.page_height:
            w = float(self.page_width) / 72
            h = float(self.page_height) / 72
            return f"{w:.3g} × {h:.3g} in"
        return "—"

    @property
    def preflight_message_pairs(self):
        """Yield 2-tuples of (message, image) in order for templates.

        Some older jobs may not have images stored, hence the zip is
        defensive.
        """
        msgs = self.preflight_messages or []
        imgs = self.preflight_images or []
        # ensure same length by padding imgs with empty strings
        if len(imgs) < len(msgs):
            imgs = imgs + [""] * (len(msgs) - len(imgs))
        return list(zip(msgs, imgs, strict=False))

    @property
    def preflight_header_image(self):
        """Return a randomly selected image from the per-rule preflight images.

        When multiple errors are present this picks a different image on each
        render, giving the header some variety.  Falls back to the
        status-based defaults when no per-rule images are available.
        """
        import random

        imgs = [img for img in (self.preflight_images or []) if img]
        if imgs:
            chosen = random.choice(imgs)
            # Existing jobs persisted before the PNG -> WebP migration may still
            # store ".png" filenames in JSONField; normalize them cleanly.
            if chosen.endswith(".png"):
                return f"{chosen[:-4]}.webp"
            return chosen
        if self.preflight_status == "ok":
            return "medal.webp"
        if self.preflight_status == "error":
            return "caution_tape.webp"
        return "yield.webp"
