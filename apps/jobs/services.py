"""Business logic for job intake and metadata extraction."""

import logging
import re
import unicodedata
from pathlib import Path

from core.pdf_utils import (
    extract_pdf_metadata,
    validate_and_repair_pdf,
    validate_pdf_file,
)

logger = logging.getLogger(__name__)

FIERY_TITLE_MAX_LENGTH = 80
_FILE_EXT_RE = re.compile(r"\.(?:pdf|png|jpe?g|tiff?)$", re.IGNORECASE)
_IMPOSED_SUFFIX_RE = re.compile(r"(?:[_\s-]+imposed)+$", re.IGNORECASE)
_UNICODE_PUNCT_TRANS = str.maketrans(
    {
        "\u00d7": "x",  # ×
        "\u2013": "-",  # –
        "\u2014": "-",  # —
        "\u2212": "-",  # −
        "\u2018": "'",  # ‘
        "\u2019": "'",  # ’
        "\u201c": '"',  # “
        "\u201d": '"',  # ”
        "\u00a0": " ",  # NBSP
    }
)

__all__ = [
    "FIERY_TITLE_MAX_LENGTH",
    "compute_fiery_name",
    "extract_pdf_metadata",
    "generate_job_thumbnail",
    "impose_job_to_storage",
    "purge_unsaved_jobs",
    "resolve_and_persist_job_spec",
    "resolve_job_spec_for_job",
    "run_preflight_for_job",
    "sanitize_fiery_title",
    "validate_and_repair_pdf",
    "validate_pdf_file",
]


def resolve_job_spec_for_job(
    job, *, fiery_properties=None, validate_fiery: bool = True, warn: bool = True
):
    """Resolve a job's JobSpec through its Option A product option.

    Jobs carry their product option reference fields (product + cutter
    profile + paper stock); geometry comes from the chosen CutterProfile,
    media from the chosen PaperStock, and print settings from the stock's own
    folded print preset. Jobs without a product option cannot resolve and
    raise ``ValueError``.
    """
    if getattr(job, "product_id", None) and (
        getattr(job, "cutter_profile_id", None) or getattr(job, "paper_stock_id", None)
    ):
        from apps.impose.options import resolve_product_job_spec

        return resolve_product_job_spec(
            job.product,
            job.cutter_profile,
            job.paper_stock,
            fiery_properties=fiery_properties,
            validate_fiery=validate_fiery,
            warn=warn,
        )
    raise ValueError("Job has no product option assigned.")


def resolve_and_persist_job_spec(job, *, commit: bool = True, fiery_properties=None):
    """Resolve the job's JobSpec and persist the JSON snapshot on the job."""
    spec = resolve_job_spec_for_job(job, fiery_properties=fiery_properties)
    if commit:
        _persist_job_spec(job, spec)
    return spec


def sanitize_fiery_title(
    raw_title: str,
    *,
    fallback: str = "Ember Job",
    max_length: int = FIERY_TITLE_MAX_LENGTH,
) -> str:
    """Normalize a job title into a short, readable, ASCII-safe Fiery title.

    Strips file extensions and trailing ``_imposed`` suffixes, converts common
    Unicode punctuation (e.g. ``×`` -> ``x``) to ASCII, removes slashes and
    control characters, collapses repeated whitespace, and truncates cleanly.
    """
    text = str(raw_title or "").strip()
    if text:
        text = text.replace("/", " ").replace("\\", " ")
        text = _FILE_EXT_RE.sub("", text).strip()
        text = _IMPOSED_SUFFIX_RE.sub("", text).strip()
        text = text.translate(_UNICODE_PUNCT_TRANS)
        text = (
            unicodedata.normalize("NFKD", text)
            .encode("ascii", "ignore")
            .decode("ascii")
        )
        # Drop control characters and collapse whitespace
        text = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in text)
        text = re.sub(r"\s+", " ", text).strip(" _-.")
        if max_length > 0 and len(text) > max_length:
            text = text[:max_length].rstrip(" _-.")
    if text:
        return text
    return fallback


def compute_fiery_name(job) -> str:
    """Return the simplified job title sent to the Fiery print queue.

    Uses the clean stem of the job's name without prepending paper stock/preset
    names or appending barcode/``_imposed`` suffixes.
    """
    pk = getattr(job, "pk", None)
    fallback = f"job-{str(pk)[:8]}" if pk else "Ember Job"
    return sanitize_fiery_title(getattr(job, "name", "") or "", fallback=fallback)


def run_preflight_for_job(job, pdf_bytes: bytes | None = None) -> None:
    """
    Run preflight checks on *job* and persist the results.

    If *pdf_bytes* is not provided the job's file is opened from storage.
    Trim dimensions are taken from the template pairing JobSpec/CutterProfile.
    If no template or trim dimensions are available, the checks are skipped.
    """
    from .preflight import run_preflight

    trim_w = trim_h = 0.0
    # Trim dims come from the job's product-option cutter profile.
    profile = job.cutter_profile if getattr(job, "cutter_profile_id", None) else None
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
    elif getattr(job, "product_id", None) and job.product is not None:
        if job.product.final_width and job.product.final_height:
            trim_w = float(job.product.final_width)
            trim_h = float(job.product.final_height)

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
            fit_mode=getattr(job, "fit_mode", "") or "stretch",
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

    Delegates to the shared Option A helper
    :func:`apps.impose.services.profile_imposition_target`.
    """
    from apps.impose.services import profile_imposition_target

    return profile_imposition_target(profile)


def impose_job_to_storage(job) -> None:
    """Stream *job.file* through imposition to a temp file and save ``job.imposed_file``.

    Shared by ``process_job_task`` and ``impose_job_task`` so there is one
    imposition pipeline. Deletes any previous ``imposed_file`` to avoid leaking
    orphaned files on the media disk during re-imposition.

    Jobs impose straight from their product option's CutterProfile via the
    shared :func:`apps.impose.services.profile_imposition_target` helper; the
    resolved JobSpec snapshot is persisted before imposing.
    """
    import os
    import tempfile

    from django.conf import settings
    from django.core.files import File

    from apps.impose.services import impose_from_template
    from core.services import get_job_barcode_config

    if not getattr(job, "product_id", None):
        raise ValueError("Job has no product option assigned.")

    if getattr(job, "cutter_profile_id", None) and job.cutter_profile is not None:
        profile_source = job.cutter_profile
    elif getattr(job, "paper_stock_id", None) and job.paper_stock is not None:
        from apps.impose.options import sheet_only_imposition_target

        profile_source = sheet_only_imposition_target(job.product, job.paper_stock)
    else:
        raise ValueError("Job has no product option assigned.")

    # Resolve and persist the immutable JobSpec snapshot before imposing.
    resolve_and_persist_job_spec(job, commit=True)
    target = _profile_imposition_target(profile_source)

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
