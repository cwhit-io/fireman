"""Generic PDF utility functions shared across apps."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _extract_reader_metadata(reader) -> dict:
    """Extract page count and first-page mediabox dimensions from a PdfReader."""
    meta: dict = {
        "page_count": len(reader.pages),
        "page_width": None,
        "page_height": None,
    }
    if reader.pages:
        mb = reader.pages[0].mediabox
        meta["page_width"] = float(mb.width)
        meta["page_height"] = float(mb.height)
    return meta


def validate_pdf_file(
    file_field,
) -> tuple[bool, bytes | None, list[str], dict]:
    """Validate a PDF directly from a file handle without buffering clean files.

    Returns ``(ok, repaired_bytes, warnings, metadata)``:
    - When ``ok`` is ``True`` and ``repaired_bytes`` is ``None``, the original
      uploaded file is valid and can be saved directly without copying.
    - When ``ok`` is ``True`` and ``repaired_bytes`` is ``bytes``, minor errors
      were repaired and the caller should save ``repaired_bytes`` instead.
    - When ``ok`` is ``False``, the PDF is unrecoverable.
    """
    from io import BytesIO

    warnings: list[str] = []
    empty_meta: dict = {"page_count": None, "page_width": None, "page_height": None}

    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError:
        return False, None, ["pypdf is not installed; cannot validate PDF."], empty_meta

    try:
        # Avoid `with file_field.open("rb"):` on Django UploadedFile instances,
        # which closes the underlying BytesIO before the caller can save it.
        is_already_open = (
            hasattr(file_field, "read")
            and hasattr(file_field, "seek")
            and not getattr(file_field, "closed", False)
        )
        fh = file_field if is_already_open else file_field.open("rb")
        try:
            try:
                fh.seek(0)
            except Exception:
                pass
            try:
                reader = PdfReader(fh, strict=True)
                if len(reader.pages) == 0:
                    return (
                        False,
                        None,
                        ["PDF contains no pages."],
                        empty_meta,
                    )
                meta = _extract_reader_metadata(reader)
                try:
                    fh.seek(0)
                except Exception:
                    pass
                return True, None, warnings, meta
            except Exception:
                pass

            # Lenient repair fallback
            try:
                fh.seek(0)
            except Exception:
                pass
            try:
                reader = PdfReader(fh, strict=False)
                page_count = len(reader.pages)
                if page_count == 0:
                    return (
                        False,
                        None,
                        ["PDF contains no pages and could not be repaired."],
                        empty_meta,
                    )
                meta = _extract_reader_metadata(reader)
                writer = PdfWriter()
                for page in reader.pages:
                    writer.add_page(page)
                buf = BytesIO()
                writer.write(buf)
                warnings.append(
                    "The uploaded PDF had minor errors and was automatically repaired."
                )
                return True, buf.getvalue(), warnings, meta
            except Exception as exc:
                logger.warning("PDF repair failed: %s", exc)
                return (
                    False,
                    None,
                    [f"The uploaded PDF could not be read or repaired: {exc}"],
                    empty_meta,
                )
        finally:
            if not is_already_open:
                try:
                    fh.close()
                except Exception:
                    pass
    except Exception as exc:
        return False, None, [f"Could not read uploaded file: {exc}"], empty_meta


def validate_and_repair_pdf(file_field) -> tuple[bytes | None, list[str]]:
    """
    Try to open the PDF, optionally repair it, and return (repaired_bytes, warnings).

    Returns ``(None, warnings)`` if the file is unrecoverable.
    Returns ``(bytes, warnings)`` on success — bytes may be the original content
    or a repaired/re-written copy.
    """
    ok, repaired_bytes, warnings, _meta = validate_pdf_file(file_field)
    if not ok:
        return None, warnings
    if repaired_bytes is not None:
        return repaired_bytes, warnings
    try:
        with file_field.open("rb") as fh:
            return fh.read(), warnings
    except Exception as exc:
        return None, [f"Could not read uploaded file: {exc}"]


def extract_pdf_metadata(job) -> None:
    """Read page count and page size from the uploaded PDF and save them to *job*."""
    try:
        from pypdf import PdfReader

        with job.file.open("rb") as fh:
            reader = PdfReader(fh)
            job.page_count = len(reader.pages)
            if reader.pages:
                page = reader.pages[0]
                mb = page.mediabox
                job.page_width = float(mb.width)
                job.page_height = float(mb.height)
        job.save(update_fields=["page_count", "page_width", "page_height"])
    except Exception as exc:
        logger.exception("Failed to extract PDF metadata for job %s: %s", job.pk, exc)
        job.error_message = str(exc)
        job.status = job.Status.ERROR
        job.save(update_fields=["error_message", "status"])
