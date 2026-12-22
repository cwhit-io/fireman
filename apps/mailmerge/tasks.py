import logging
import os
import tempfile
from pathlib import Path

from celery import shared_task
from django.conf import settings
from django.core.files import File

logger = logging.getLogger(__name__)


def _media_tmp_dir() -> str | None:
    return str(settings.MEDIA_ROOT) if Path(settings.MEDIA_ROOT).is_dir() else None


@shared_task
def process_mail_merge_task(job_id: str) -> None:
    """Run the mail-merge for a MailMergeJob asynchronously.

    Produces two output files by default (merged PDF is skipped to avoid
    generating a potentially very large file):

    1. ``gangup_file`` — artwork gang-up press sheet (N-up, for Fiery master).
    2. ``address_pdf_file`` — address step-and-repeat PDF (one sheet per N records).

    Call :func:`generate_merged_pdf_task` to generate the full merged PDF on demand.
    """
    from .models import MailMergeJob
    from .services import (
        build_address_steprepeat,
        build_artwork_gangup,
        compute_gangup_grid,
        parse_usps_csv,
    )

    try:
        job = MailMergeJob.objects.get(pk=job_id)
    except MailMergeJob.DoesNotExist:
        logger.error("MailMergeJob %s not found", job_id)
        return

    job.status = MailMergeJob.Status.PROCESSING
    job.error_message = ""
    job.save(update_fields=["status", "error_message"])

    try:
        # Load site-wide address block config
        from .models import AddressBlockConfig

        addr_config = AddressBlockConfig.get_solo()
        cfg_font_name = addr_config.font_name or None
        cfg_font_size = float(addr_config.font_size) if addr_config.font_size else None
        cfg_line_height = (
            float(addr_config.line_height) if addr_config.line_height else None
        )
        cfg_fields = addr_config.csv_fields or None
        cfg_barcode_font_size = (
            float(addr_config.barcode_font_size)
            if addr_config.barcode_font_size
            else None
        )
        cfg_barcode_x_in = (
            float(addr_config.barcode_x_in)
            if addr_config.barcode_x_in is not None
            else None
        )
        cfg_barcode_y_in = (
            float(addr_config.barcode_y_in)
            if addr_config.barcode_y_in is not None
            else None
        )
        cfg_tray_x_in = (
            float(addr_config.tray_x_in) if addr_config.tray_x_in is not None else None
        )
        cfg_tray_y_in = (
            float(addr_config.tray_y_in) if addr_config.tray_y_in is not None else None
        )
        cfg_tray_font_size = (
            float(addr_config.tray_font_size) if addr_config.tray_font_size else None
        )
        cfg_address_template = addr_config.address_template or None
        with job.csv_file.open("rb") as csv_fh:
            records = parse_usps_csv(csv_fh)

        job.record_count = len(records)
        job.save(update_fields=["record_count"])

        if not records:
            raise ValueError("CSV file contains no address records.")

        try:
            from .services import generate_mailmerge_thumbnail

            generate_mailmerge_thumbnail(job)
        except Exception:
            logger.exception(
                "Thumbnail generation failed for mail-merge job %s", job.pk
            )

        # Resolve address block position from site-wide config
        addr_x_in = (
            float(addr_config.addr_x_in) if addr_config.addr_x_in is not None else None
        )
        addr_y_in = (
            float(addr_config.addr_y_in) if addr_config.addr_y_in is not None else None
        )

        safe_name = job.name or f"mailmerge_{job.pk}"

        # ── 1. Artwork gang-up ─────────────────────────────────────────────
        card_w = float(job.card_width) if job.card_width else None
        card_h = float(job.card_height) if job.card_height else None

        template_layout = None
        # Gang-up layout comes from the Option A product option (cutter
        # profile) when set, else the legacy imposition template, else the
        # auto-computed grid fallback.
        from .options import job_layout_source

        layout_source = job_layout_source(job)
        if layout_source is not None:
            from apps.impose.services import get_template_effective_margins

            template_layout = get_template_effective_margins(layout_source)
            sheet_w = float(template_layout["sheet_w"])
            sheet_h = float(template_layout["sheet_h"])
            cols = int(template_layout["cols"])
            rows = int(template_layout["rows"])
        else:
            sheet_w = 864.0  # 12 in
            sheet_h = 1296.0  # 18 in
            if card_w and card_h:
                cols, rows = compute_gangup_grid(card_w, card_h)
            else:
                cols, rows = 1, 1

        job.gangup_cols = cols
        job.gangup_rows = rows

        old_gangup_name = job.gangup_file.name if job.gangup_file else ""
        gangup_storage = job.gangup_file.storage
        old_addr_name = job.address_pdf_file.name if job.address_pdf_file else ""
        addr_storage = job.address_pdf_file.storage

        gangup_tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".pdf",
                prefix="ember-mm-gangup-",
                dir=_media_tmp_dir(),
                delete=False,
            ) as gangup_tmp:
                gangup_tmp_path = gangup_tmp.name
                with job.artwork_file.open("rb") as art_fh:
                    if layout_source is not None:
                        from apps.impose.services import impose_from_template

                        # The imposition engine reads geometry/barcode/duplo
                        # from the paired CutterProfile (or legacy fallback).
                        layout = template_layout or get_template_effective_margins(
                            layout_source
                        )
                        impose_from_template(
                            layout_source,
                            art_fh,
                            gangup_tmp,
                            pages_are_unique=True,
                            is_double_sided=True,
                            barcode_value=layout.get("barcode_value"),
                            barcode_x=layout["barcode_x"],
                            barcode_y=layout["barcode_y"],
                            barcode_width=layout["barcode_width"],
                            barcode_height=layout["barcode_height"],
                        )
                    else:
                        build_artwork_gangup(
                            art_fh,
                            cols,
                            rows,
                            sheet_w,
                            sheet_h,
                            gangup_tmp,
                        )

            with open(gangup_tmp_path, "rb") as fh_save:
                job.gangup_file.save(
                    f"{safe_name}_gangup.pdf", File(fh_save), save=False
                )
        finally:
            if gangup_tmp_path:
                try:
                    os.unlink(gangup_tmp_path)
                except OSError:
                    pass

        # ── 2. Address step-and-repeat PDF ────────────────────────────────
        eff_card_w = card_w or 432.0
        addr_x_pt = (eff_card_w - addr_x_in * 72.0) if addr_x_in is not None else None
        addr_y_pt = addr_y_in * 72.0 if addr_y_in is not None else None

        addr_margin_left = 0.0
        addr_margin_right = 0.0
        addr_margin_top = 0.0
        addr_margin_bottom = 0.0
        addr_bleed = 0.0
        addr_gutter_h = 0.0
        addr_gutter_v = 0.0
        if layout_source is not None:
            from apps.impose.services import get_template_effective_margins

            layout = template_layout or get_template_effective_margins(layout_source)
            addr_margin_left = layout["margin_left"]
            addr_margin_right = layout["margin_right"]
            addr_margin_top = layout["margin_top"]
            addr_margin_bottom = layout["margin_bottom"]
            addr_bleed = layout["bleed"]
            addr_gutter_h = layout["gutter_horizontal"]
            addr_gutter_v = layout["gutter_vertical"]

        addr_tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".pdf",
                prefix="ember-mm-addr-",
                dir=_media_tmp_dir(),
                delete=False,
            ) as addr_tmp:
                addr_tmp_path = addr_tmp.name
                build_address_steprepeat(
                    records,
                    card_w or 432.0,
                    card_h or 288.0,
                    cols,
                    rows,
                    sheet_w,
                    sheet_h,
                    addr_x_pt,
                    addr_y_pt,
                    addr_tmp,
                    font_name=cfg_font_name,
                    font_size=cfg_font_size,
                    line_height=cfg_line_height,
                    fields=cfg_fields,
                    barcode_font_size=cfg_barcode_font_size,
                    barcode_x=(eff_card_w - cfg_barcode_x_in * 72.0)
                    if cfg_barcode_x_in is not None
                    else None,
                    barcode_y=cfg_barcode_y_in * 72.0
                    if cfg_barcode_y_in is not None
                    else None,
                    tray_x=(eff_card_w - cfg_tray_x_in * 72.0)
                    if cfg_tray_x_in is not None
                    else None,
                    tray_y=cfg_tray_y_in * 72.0 if cfg_tray_y_in is not None else None,
                    tray_font_size=cfg_tray_font_size,
                    address_template=cfg_address_template,
                    margin_left=addr_margin_left,
                    margin_right=addr_margin_right,
                    margin_top=addr_margin_top,
                    margin_bottom=addr_margin_bottom,
                    bleed=addr_bleed,
                    gutter_horizontal=addr_gutter_h,
                    gutter_vertical=addr_gutter_v,
                )

            with open(addr_tmp_path, "rb") as fh_save:
                job.address_pdf_file.save(
                    f"{safe_name}_addresses.pdf", File(fh_save), save=False
                )
        finally:
            if addr_tmp_path:
                try:
                    os.unlink(addr_tmp_path)
                except OSError:
                    pass

        job.status = MailMergeJob.Status.DONE
        job.save(
            update_fields=[
                "gangup_file",
                "address_pdf_file",
                "gangup_cols",
                "gangup_rows",
                "status",
            ]
        )
        # Unlink previous files only after new outputs are persisted.
        if old_gangup_name and old_gangup_name != job.gangup_file.name:
            try:
                gangup_storage.delete(old_gangup_name)
            except Exception:
                pass
        if old_addr_name and old_addr_name != job.address_pdf_file.name:
            try:
                addr_storage.delete(old_addr_name)
            except Exception:
                pass
    except Exception as exc:
        logger.exception("Mail-merge failed for job %s", job_id)
        job.status = MailMergeJob.Status.ERROR
        job.error_message = str(exc)
        job.save(update_fields=["status", "error_message"])


@shared_task
def generate_merged_pdf_task(job_id: str) -> None:
    """Generate the full merged PDF for a completed MailMergeJob on demand.

    This produces ``output_file`` — one page (or two pages for duplex artwork)
    per recipient.  It is not generated automatically because the file can be
    very large for high-volume jobs.
    """
    from .models import MailMergeJob
    from .services import merge_postcards, parse_usps_csv

    try:
        job = MailMergeJob.objects.get(pk=job_id)
    except MailMergeJob.DoesNotExist:
        logger.error("MailMergeJob %s not found", job_id)
        return

    try:
        with job.csv_file.open("rb") as csv_fh:
            records = parse_usps_csv(csv_fh)

        if not records:
            raise ValueError("CSV file contains no address records.")

        # Load site-wide address block config
        from .models import AddressBlockConfig

        addr_config = AddressBlockConfig.get_solo()

        # Resolve address block position from site-wide config
        addr_x_in = (
            float(addr_config.addr_x_in) if addr_config.addr_x_in is not None else None
        )
        addr_y_in = (
            float(addr_config.addr_y_in) if addr_config.addr_y_in is not None else None
        )
        cfg_font_name = addr_config.font_name or None
        cfg_font_size = float(addr_config.font_size) if addr_config.font_size else None
        cfg_line_height = (
            float(addr_config.line_height) if addr_config.line_height else None
        )
        cfg_fields = addr_config.csv_fields or None
        cfg_barcode_font_size = (
            float(addr_config.barcode_font_size)
            if addr_config.barcode_font_size
            else None
        )
        cfg_barcode_x_in = (
            float(addr_config.barcode_x_in)
            if addr_config.barcode_x_in is not None
            else None
        )
        cfg_barcode_y_in = (
            float(addr_config.barcode_y_in)
            if addr_config.barcode_y_in is not None
            else None
        )
        cfg_tray_x_in = (
            float(addr_config.tray_x_in) if addr_config.tray_x_in is not None else None
        )
        cfg_tray_y_in = (
            float(addr_config.tray_y_in) if addr_config.tray_y_in is not None else None
        )
        cfg_tray_font_size = (
            float(addr_config.tray_font_size) if addr_config.tray_font_size else None
        )
        cfg_address_template_merged = addr_config.address_template or None

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".pdf",
                prefix="ember-mm-merged-",
                dir=_media_tmp_dir(),
                delete=False,
            ) as out_tmp:
                tmp_path = out_tmp.name
                with job.artwork_file.open("rb") as art_fh:
                    merge_postcards(
                        art_fh,
                        records,
                        out_tmp,
                        merge_page=job.merge_page or 1,
                        addr_x_in=addr_x_in,
                        addr_y_in=addr_y_in,
                        font_name=cfg_font_name,
                        font_size=cfg_font_size,
                        line_height=cfg_line_height,
                        fields=cfg_fields,
                        barcode_font_size=cfg_barcode_font_size,
                        barcode_x_in=cfg_barcode_x_in,
                        barcode_y_in=cfg_barcode_y_in,
                        tray_x_in=cfg_tray_x_in,
                        tray_y_in=cfg_tray_y_in,
                        tray_font_size=cfg_tray_font_size,
                        address_template=cfg_address_template_merged,
                    )
            safe_name = job.name or f"mailmerge_{job.pk}"
            old_output_name = job.output_file.name if job.output_file else ""
            output_storage = job.output_file.storage

            with open(tmp_path, "rb") as fh_save:
                job.output_file.save(
                    f"{safe_name}_merged.pdf", File(fh_save), save=False
                )
            job.save(update_fields=["output_file"])
            if old_output_name and old_output_name != job.output_file.name:
                try:
                    output_storage.delete(old_output_name)
                except Exception:
                    pass
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        logger.exception("Merged PDF generation failed for job %s", job_id)
