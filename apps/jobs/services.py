"""Business logic for job intake and metadata extraction."""

import logging
from pathlib import Path

from core.pdf_utils import (
    extract_pdf_metadata,
    validate_and_repair_pdf,
    validate_pdf_file,
)

logger = logging.getLogger(__name__)

__all__ = [
    "compute_fiery_name",
    "extract_pdf_metadata",
    "generate_job_thumbnail",
    "impose_job_to_storage",
    "printer_profile_override_for_job",
    "purge_unsaved_jobs",
    "resolve_and_persist_job_spec",
    "resolve_job_spec_for_job",
    "run_preflight_for_job",
    "validate_and_repair_pdf",
    "validate_pdf_file",
]


def printer_profile_override_for_job(job, template):
    """Return a job PrinterProfile when it intentionally differs from template."""
    job_profile_id = getattr(job, "printer_profile_id", None)
    template_profile_id = getattr(template, "printer_profile_id", None)
    if job_profile_id is not None and job_profile_id != template_profile_id:
        return getattr(job, "printer_profile", None)
    return None


def resolve_job_spec_for_job(job, *, fiery_properties=None):
    """Resolve a job's JobSpec through its Option A product option when set.

    Product-option jobs (``uses_product_option`` with product + cutter
    profile assigned) resolve via
    :func:`apps.impose.options.resolve_product_job_spec` — geometry from the
    chosen CutterProfile, media from the chosen PaperStock, print settings
    from the job's PrinterProfile override, else the PrinterProfile mapped to
    the stock, else the stock's own folded preset. Every other job keeps the
    legacy ImpositionTemplate resolution unchanged.
    """
    if (
        getattr(job, "uses_product_option", False)
        and getattr(job, "product_id", None)
        and getattr(job, "cutter_profile_id", None)
    ):
        from apps.impose.options import resolve_product_job_spec

        printer_profile = (
            job.printer_profile if getattr(job, "printer_profile_id", None) else None
        )
        return resolve_product_job_spec(
            job.product,
            job.cutter_profile,
            job.paper_stock,
            printer_profile=printer_profile,
            fiery_properties=fiery_properties,
        )

    from apps.impose.jobspec import resolve_job_spec

    template = job.imposition_template
    if template is None:
        raise ValueError("No imposition template assigned.")
    return resolve_job_spec(
        template,
        paper_stock_override=getattr(job, "paper_stock", None),
        printer_profile_override=printer_profile_override_for_job(job, template),
        fiery_properties=fiery_properties,
    )


def resolve_and_persist_job_spec(job, *, commit: bool = True, fiery_properties=None):
    """Resolve the job's JobSpec and persist the JSON snapshot on the job."""
    spec = resolve_job_spec_for_job(job, fiery_properties=fiery_properties)
    if commit:
        _persist_job_spec(job, spec)
    return spec


def compute_fiery_name(job) -> str:
    """Return the job title as it will appear on the Fiery print queue.

    The title follows the pattern: ``{preset}_{stem}_{barcode}``
    matching what ``process_job_task`` sends via lpr.
    """
    from core.services import get_job_barcode_config

    preset_name = ""
    spec = getattr(job, "job_spec", None)
    if isinstance(spec, dict):
        print_block = spec.get("print") if isinstance(spec.get("print"), dict) else {}
        preset_name = str(print_block.get("printer_profile_name") or "")
    if not preset_name and getattr(job, "printer_profile_id", None):
        preset_name = job.printer_profile.name if job.printer_profile else ""
    if not preset_name and getattr(job, "imposition_template_id", None):
        tmpl = job.imposition_template
        if tmpl is not None and tmpl.printer_profile_id and tmpl.printer_profile:
            preset_name = tmpl.printer_profile.name
    raw_name = Path(job.name).stem if job.name else f"job-{job.pk}"
    bc = get_job_barcode_config(job)
    barcode_suffix = f"_{bc['barcode_value']}" if bc["barcode_value"] else ""
    if preset_name:
        return f"{preset_name}_{raw_name}{barcode_suffix}"
    return f"{raw_name}{barcode_suffix}"


def run_preflight_for_job(job, pdf_bytes: bytes | None = None) -> None:
    """
    Run preflight checks on *job* and persist the results.

    If *pdf_bytes* is not provided the job's file is opened from storage.
    Trim dimensions are taken from the template pairing JobSpec/CutterProfile.
    If no template or trim dimensions are available, the checks are skipped.
    """
    from .preflight import run_preflight

    trim_w = trim_h = 0.0
    # Trim dims come from the paired cutter profile: the template's profile
    # for legacy jobs (identical geometry while the transition bridge
    # template is assigned), else the job's own product-option profile.
    tmpl = (
        job.imposition_template
        if getattr(job, "imposition_template_id", None)
        else None
    )
    profile = getattr(tmpl, "cutter_profile", None) if tmpl is not None else None
    if profile is None and getattr(job, "cutter_profile_id", None):
        profile = job.cutter_profile
    if profile is not None:
        from apps.impose.jobspec import JobSpecError, resolve_profile_geometry

        try:
            geometry, _warnings = resolve_profile_geometry(
                profile, validate_fit=False, warn=False
            )
            cut_w = geometry.cut_width
            cut_h = geometry.cut_height
        except JobSpecError:
            from apps.impose.options import cutter_cut_dims

            dims = cutter_cut_dims(profile)
            cut_w = dims[0] if dims else None
            cut_h = dims[1] if dims else None
        if cut_w is not None and cut_h is not None:
            trim_w = float(cut_w)
            trim_h = float(cut_h)

    if pdf_bytes is None:
        try:
            with job.file.open("rb") as fh:
                pdf_bytes = fh.read()
        except Exception as exc:
            logger.warning("Preflight: could not read file for job %s: %s", job.pk, exc)
            return

    try:
        result = run_preflight(
            pdf_bytes,
            trim_w,
            trim_h,
            fit_mode=getattr(job, "fit_mode", "") or "cover",
        )
    except Exception as exc:
        logger.exception("Preflight failed for job %s: %s", job.pk, exc)
        return

    metadata_fields = []
    if result.page_count:
        job.page_count = result.page_count
        job.page_width, job.page_height = result.original_size
        metadata_fields = ["page_count", "page_width", "page_height"]

    # If preflight corrected the orientation, write and persist the rotated
    # source file first, then remove the old path so I/O errors cannot lose it.
    if result.corrected_bytes is not None:
        try:
            from django.core.files.base import ContentFile

            old_name = job.file.name if job.file else ""
            storage = job.file.storage
            fname = old_name.split("/")[-1] if old_name else "source.pdf"
            job.file.save(fname, ContentFile(result.corrected_bytes), save=False)
            new_name = job.file.name

            # Preflight only rewrites the source for a quarter turn.
            job.page_width, job.page_height = job.page_height, job.page_width
            job.save(update_fields=["file", *metadata_fields])
            if old_name and old_name != new_name:
                try:
                    storage.delete(old_name)
                except Exception:
                    logger.warning(
                        "Could not delete old source file %r for job %s",
                        old_name,
                        job.pk,
                    )
            logger.info(
                "Replaced source file with orientation-corrected PDF for job %s", job.pk
            )
        except Exception as exc:
            logger.warning("Could not save corrected PDF for job %s: %s", job.pk, exc)

    job.preflight_status = result.status
    job.preflight_rules_triggered = result.rules_triggered
    job.preflight_messages = result.messages
    # new field to keep photo name per message (same order)
    job.preflight_images = getattr(result, "images", [])
    job.preflight_notes = result.notes
    job.preflight_acknowledged = False
    job.save(
        update_fields=[
            *metadata_fields,
            "preflight_status",
            "preflight_rules_triggered",
            "preflight_messages",
            "preflight_images",
            "preflight_notes",
            "preflight_acknowledged",
        ]
    )


THUMBNAIL_MAX_PX = 192
_PDFTOPPM_TIMEOUT = 15


def _run_pdftoppm_on_path(
    src_path: Path, max_px: int = THUMBNAIL_MAX_PX
) -> bytes | None:
    """Rasterize page 1 of *src_path* to JPEG bytes via pdftoppm."""
    import shutil
    import subprocess
    import tempfile

    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        logger.warning("pdftoppm not found; cannot generate job thumbnails")
        return None

    with tempfile.TemporaryDirectory(prefix="ember-thumb-") as tmp:
        prefix = Path(tmp) / "thumb"
        try:
            subprocess.run(
                [
                    pdftoppm,
                    "-jpeg",
                    "-f",
                    "1",
                    "-l",
                    "1",
                    "-scale-to",
                    str(max_px),
                    str(src_path),
                    str(prefix),
                ],
                check=True,
                capture_output=True,
                timeout=_PDFTOPPM_TIMEOUT,
            )
        except (
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            OSError,
        ) as exc:
            logger.warning("pdftoppm failed: %s", exc)
            return None

        # pdftoppm writes {prefix}-1.jpg (sometimes .jpeg)
        for candidate in prefix.parent.glob(f"{prefix.name}-1.*"):
            data = candidate.read_bytes()
            if data:
                return data
    return None


def render_pdf_first_page_jpeg(
    pdf_bytes: bytes, max_px: int = THUMBNAIL_MAX_PX
) -> bytes | None:
    """Rasterize page 1 of a PDF to a JPEG using pdftoppm. Returns None on failure."""
    import tempfile

    if not pdf_bytes:
        return None
    with tempfile.TemporaryDirectory(prefix="ember-thumb-src-") as tmp:
        src = Path(tmp) / "in.pdf"
        src.write_bytes(pdf_bytes)
        return _run_pdftoppm_on_path(src, max_px=max_px)


def render_file_field_first_page_jpeg(
    file_field, max_px: int = THUMBNAIL_MAX_PX
) -> bytes | None:
    """Rasterize page 1 of a Django FileField without reading it into RAM when local."""
    try:
        local_path = Path(file_field.path)
        if local_path.is_file():
            return _run_pdftoppm_on_path(local_path, max_px=max_px)
    except (NotImplementedError, AttributeError, ValueError):
        pass

    try:
        with file_field.open("rb") as fh:
            pdf_bytes = fh.read()
    except Exception:
        return None
    return render_pdf_first_page_jpeg(pdf_bytes, max_px=max_px)


def generate_job_thumbnail(job) -> bool:
    """Create or replace ``job.thumbnail`` from the original PDF. Returns True on success."""
    from django.core.files.base import ContentFile

    source = job.file if job.file else None
    if source and not source.storage.exists(source.name):
        source = None
    if (
        source is None
        and job.imposed_file
        and job.imposed_file.storage.exists(job.imposed_file.name)
    ):
        source = job.imposed_file
    if not source:
        return False

    jpeg = render_file_field_first_page_jpeg(source)
    if not jpeg:
        return False

    if job.thumbnail:
        try:
            job.thumbnail.delete(save=False)
        except Exception:
            pass
    job.thumbnail.save(f"{job.pk}.jpg", ContentFile(jpeg), save=False)
    job.save(update_fields=["thumbnail"])
    return True


def _persist_job_spec(job, spec) -> None:
    """Persist a resolved JobSpec snapshot (and its stock) on *job*."""
    update_fields = ["job_spec", "updated_at"]
    job.job_spec = spec.to_dict()
    stock_id = spec.media.paper_stock_id
    if stock_id is not None and getattr(job, "paper_stock_id", None) != stock_id:
        job.paper_stock_id = stock_id
        update_fields.append("paper_stock")
    if getattr(job, "pk", None) is not None:
        job.save(update_fields=update_fields)


def _profile_imposition_target(profile):
    """Shim exposing a CutterProfile through the template-shaped interface.

    ``apps.impose.services.impose_from_template`` reads all geometry, grid,
    barcode, and line definitions from ``template.cutter_profile`` via
    ``resolve_geometry``/``get_template_effective_margins``; this namespace
    lets Option A product jobs impose straight from their chosen CutterProfile
    without touching the impose layer.
    """
    from types import SimpleNamespace

    return SimpleNamespace(
        cutter_profile=profile,
        name=str(getattr(profile, "name", "") or ""),
        pk=getattr(profile, "pk", None),
    )


def impose_job_to_storage(job, tmpl=None) -> None:
    """Stream *job.file* through imposition to a temp file and save ``job.imposed_file``.

    Shared by ``process_job_task`` and ``impose_job_task`` so there is one
    imposition pipeline. Deletes any previous ``imposed_file`` to avoid leaking
    orphaned files on the media disk during re-imposition.

    Product-option jobs (Option A) resolve their JobSpec through
    ``resolve_product_job_spec`` and impose straight from the chosen
    CutterProfile; every other job keeps the legacy template pipeline. An
    explicit *tmpl* override whose cutter profile differs from the job's
    product option imposes (and resolves) through that template instead.
    """
    import os
    import tempfile

    from django.conf import settings
    from django.core.files import File

    from apps.impose.services import impose_from_template
    from core.services import get_job_barcode_config

    template = tmpl or job.imposition_template
    use_product = bool(
        getattr(job, "uses_product_option", False) is True
        and getattr(job, "cutter_profile_id", None)
        and job.cutter_profile is not None
        and (
            template is None
            or getattr(template, "cutter_profile_id", None) == job.cutter_profile_id
        )
    )
    if not use_product and template is None:
        raise ValueError("No imposition template assigned.")

    # Resolve and persist the immutable JobSpec snapshot before imposing.
    if use_product:
        resolve_and_persist_job_spec(job, commit=True)
        target = _profile_imposition_target(job.cutter_profile)
    else:
        from apps.impose.jobspec import resolve_job_spec

        spec = resolve_job_spec(
            template,
            paper_stock_override=getattr(job, "paper_stock", None),
            printer_profile_override=printer_profile_override_for_job(job, template),
        )
        _persist_job_spec(job, spec)
        target = template

    bc = get_job_barcode_config(job)
    stem = Path(job.name).stem if job.name else f"job_{job.pk}"
    barcode_suffix = f"_{bc['barcode_value']}" if bc["barcode_value"] else ""
    imposed_name = f"{stem}{barcode_suffix}_imposed.pdf"

    tmp_dir = str(settings.MEDIA_ROOT) if Path(settings.MEDIA_ROOT).is_dir() else None
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=".pdf", prefix="ember-impose-", dir=tmp_dir, delete=False
        ) as tmp_out:
            tmp_path = tmp_out.name
            with job.file.open("rb") as fh_in:
                impose_from_template(
                    target,
                    fh_in,
                    tmp_out,
                    pages_are_unique=job.pages_are_unique,
                    is_double_sided=job.is_double_sided,
                    barcode_value=bc["barcode_value"],
                    barcode_x=bc["barcode_x"],
                    barcode_y=bc["barcode_y"],
                    barcode_width=bc["barcode_width"],
                    barcode_height=bc["barcode_height"],
                    fit_mode=job.fit_mode,
                )

        old_name = job.imposed_file.name if job.imposed_file else ""
        storage = job.imposed_file.storage

        with open(tmp_path, "rb") as fh_save:
            job.imposed_file.save(imposed_name, File(fh_save), save=False)
        new_name = job.imposed_file.name
        if not job._state.adding:
            job.save(update_fields=["imposed_file", "updated_at"])

        if old_name and old_name != new_name:
            try:
                storage.delete(old_name)
            except Exception:
                pass
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def purge_unsaved_jobs(*, days: int = 30, dry_run: bool = False) -> dict:
    """Delete unsaved print jobs older than *days*. Returns a result dict.

    Each job is deleted via ``Model.delete()`` so file-cleanup signals run.
    """
    from datetime import timedelta

    from django.utils import timezone

    from .models import PrintJob

    cutoff = timezone.now() - timedelta(days=days)
    qs = PrintJob.objects.filter(created_at__lt=cutoff, is_saved=False)
    count = qs.count()
    if dry_run:
        return {"count": count, "deleted": 0, "dry_run": True, "days": days}

    deleted = 0
    for job in qs.iterator():
        job.delete()
        deleted += 1
    return {"count": count, "deleted": deleted, "dry_run": False, "days": days}
