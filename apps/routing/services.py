"""
Send PDFs to Fiery via LPD (lpr), IPP (lp), or Fiery REST API v5.
"""

from __future__ import annotations

import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)

# Map common press-sheet dimensions (PDF points, portrait) to PPD PageSize names.
# Tolerance of ±3 pt (~0.04") handles rounding differences between PDF writers.
_SHEET_SIZE_PPD: list[tuple[int, int, str]] = [
    (612, 792, "Letter"),  # 8.5 × 11"
    (792, 1224, "Tabloid"),  # 11 × 17"
    (864, 1296, "TabloidExtra"),  # 12 × 18"
    (936, 1368, "13x19"),  # 13 × 19"
    (907, 1382, "13x19.2R"),  # 13 × 19.2"
    (907, 1339, "12.6x18.5"),  # 12.6 × 18.5"
    (907, 1382, "12.6x19.2"),  # 12.6 × 19.2"
    (936, 1296, "13x18"),  # 13 × 18"
    (612, 1008, "Legal"),  # 8.5 × 14"
    (396, 612, "Statement"),  # 5.5 × 8.5"
    (595, 842, "A4"),  # A4
    (420, 595, "A5"),  # A5
]
_PPD_SIZE_TOL = 3  # points


def _ppd_name_for_dimensions(w: int, h: int) -> str:
    """Return a CUPS/Fiery PPD PageSize name for integer point dimensions."""
    for sw, sh, name in _SHEET_SIZE_PPD:
        if (abs(w - sw) <= _PPD_SIZE_TOL and abs(h - sh) <= _PPD_SIZE_TOL) or (
            abs(w - sh) <= _PPD_SIZE_TOL and abs(h - sw) <= _PPD_SIZE_TOL
        ):
            return name
    return f"Custom.{w}x{h}"


def _page_size_ppd_name(
    pdf_path: str, sheet_size_pt: tuple[float, float] | None = None
) -> str | None:
    """Return a CUPS/Fiery PPD PageSize string for the first page of *pdf_path*.

    When *sheet_size_pt* ``(width_pt, height_pt)`` is already known from the
    job's imposition template, skips parsing the PDF header.
    """
    if sheet_size_pt is not None:
        w, h = round(float(sheet_size_pt[0])), round(float(sheet_size_pt[1]))
        if w > 0 and h > 0:
            return _ppd_name_for_dimensions(w, h)

    try:
        from pypdf import PdfReader

        reader = PdfReader(pdf_path)
        if not reader.pages:
            return None
        mb = reader.pages[0].mediabox
        w = round(float(mb.width))
        h = round(float(mb.height))
    except Exception:
        logger.warning("Could not read page dimensions from %r", pdf_path)
        return None

    return _ppd_name_for_dimensions(w, h)


def _page_size_already_set(
    fiery_options: dict,
    extra_lpr_options: str,
    extra_attributes: dict[str, str] | None = None,
) -> bool:
    """Return True if PageSize is already covered by the preset's or extra options."""
    if "PageSize" in (fiery_options or {}):
        return True
    if "PageSize" in (extra_attributes or {}):
        return True
    for line in (extra_lpr_options or "").splitlines():
        if line.strip().startswith("PageSize="):
            return True
    return False


class CupsCommandError(subprocess.CalledProcessError):
    """Subprocess error for ``lpr``/``lp`` that surfaces captured stderr."""

    def __str__(self) -> str:
        prog = (
            str(self.cmd[0])
            if isinstance(self.cmd, list | tuple) and self.cmd
            else "CUPS command"
        )
        detail = (self.stderr or self.output or "").strip()
        if detail:
            return f"{prog} failed (exit {self.returncode}): {detail}"
        return super().__str__()


def _merge_cups_options(
    preset,
    extra_attributes: dict[str, str] | None,
    duplex_override: str | None,
) -> dict[str, str]:
    """Merge preset Fiery/CUPS options with extra attributes and duplex override.

    Replacing ``EFDuplex`` / ``sides`` in place avoids emitting duplicate
    conflicting ``-o EFDuplex=...`` flags in the same ``lpr``/``lp`` command.
    """
    merged: dict[str, str] = {}
    for source in (preset.fiery_options or {}, extra_attributes or {}):
        for key, value in source.items():
            if value:
                merged[str(key)] = str(value)

    if duplex_override:
        if preset.fiery_options or "EFDuplex" in merged:
            ef_duplex_map = {
                "duplex_long": "TopTop",
                "duplex_short": "TopBottom",
                "simplex": "False",
            }
            merged["EFDuplex"] = ef_duplex_map.get(duplex_override, "False")
            merged.pop("sides", None)
        else:
            sides_map = {
                "duplex_long": "two-sided-long-edge",
                "duplex_short": "two-sided-short-edge",
                "simplex": "one-sided",
            }
            merged["sides"] = sides_map.get(duplex_override, duplex_override)
            merged.pop("EFDuplex", None)

    return merged


def _build_lpr_command(
    preset,
    pdf_path: str,
    title: str = "",
    duplex_override: str | None = None,
    print_user: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    extra_attributes: dict[str, str] | None = None,
) -> list[str]:
    """Build the lpr command list for the given preset."""
    from django.conf import settings

    if print_user is None:
        print_user = getattr(settings, "FIERY_PRINT_USER", "Ember")
    cmd = [
        "lpr",
        "-P",
        preset.printer_queue,
        "-#",
        str(preset.copies),
        "-U",
        print_user,
    ]

    if title:
        cmd += ["-T", title]

    # Prevent the printer from auto-scaling the PDF to fit its media.
    # fit-to-page=false is the generic CUPS attribute; EFScaleToFit=OFF is the
    # Fiery-native PPD key.  Both are sent so either path is covered.
    cmd += ["-o", "fit-to-page=false"]
    cmd += ["-o", "EFScaleToFit=OFF"]

    # Tell CUPS the correct PageSize so it does not default to Letter.
    # Without this, the PPD default (usually Letter/8.5×11) overrides the
    # actual PDF dimensions before the job even reaches Fiery.
    if not _page_size_already_set(
        preset.fiery_options, preset.extra_lpr_options, extra_attributes
    ):
        ps = _page_size_ppd_name(pdf_path, sheet_size_pt=sheet_size_pt)
        if ps:
            cmd += ["-o", f"PageSize={ps}"]

    # New-style Fiery PPD options merged with extra_attributes and duplex override.
    merged_options = _merge_cups_options(preset, extra_attributes, duplex_override)
    for key, value in merged_options.items():
        if value:
            cmd += ["-o", f"{key}={value}"]

    # Free-text extra options always appended last
    for line in (preset.extra_lpr_options or "").splitlines():
        line = line.strip()
        if line:
            cmd += ["-o", line]

    cmd.append(pdf_path)
    return cmd


def send_to_fiery_lpr(
    pdf_path: str,
    preset,
    dry_run: bool = False,
    title: str = "",
    duplex_override: str | None = None,
    print_user: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    extra_attributes: dict[str, str] | None = None,
) -> subprocess.CompletedProcess | None:
    """
    Send *pdf_path* to Fiery via lpr using *preset*.

    If *dry_run* is True, log the command but do not execute it.
    Raises CupsCommandError (subclass of subprocess.CalledProcessError) on failure.
    """
    if not shutil.which("lpr"):
        raise OSError("lpr is not available on this system.")

    cmd = _build_lpr_command(
        preset,
        pdf_path,
        title=title,
        duplex_override=duplex_override,
        print_user=print_user,
        sheet_size_pt=sheet_size_pt,
        extra_attributes=extra_attributes,
    )
    logger.info("Sending to Fiery via lpr: %s", " ".join(cmd))

    if dry_run:
        return None

    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise CupsCommandError(
            exc.returncode, exc.cmd, output=exc.output, stderr=exc.stderr
        ) from exc


def send_to_fiery_ipp(
    pdf_path: str,
    printer_uri: str,
    preset,
    dry_run: bool = False,
    title: str = "",
    print_user: str | None = None,
    duplex_override: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    extra_attributes: dict[str, str] | None = None,
) -> subprocess.CompletedProcess | None:
    """
    Send *pdf_path* to Fiery via IPP using `lp`.

    *duplex_override* (simplex / duplex_long / duplex_short) overrides the
    preset's duplex for this job only.
    """
    if not shutil.which("lp"):
        raise OSError("lp is not available on this system.")

    from django.conf import settings

    if print_user is None:
        print_user = getattr(settings, "FIERY_PRINT_USER", "Ember")
    cmd = ["lp", "-d", printer_uri, "-n", str(preset.copies), "-U", print_user]
    if title:
        cmd += ["-t", title]

    # Prevent the printer from auto-scaling the PDF to fit its media.
    # fit-to-page=false is the generic CUPS attribute; EFScaleToFit=OFF is the
    # Fiery-native PPD key.  Both are sent so either path is covered.
    cmd += ["-o", "fit-to-page=false"]
    cmd += ["-o", "EFScaleToFit=OFF"]

    # Tell CUPS the correct PageSize so it does not default to Letter.
    if not _page_size_already_set(
        preset.fiery_options, preset.extra_lpr_options, extra_attributes
    ):
        ps = _page_size_ppd_name(pdf_path, sheet_size_pt=sheet_size_pt)
        if ps:
            cmd += ["-o", f"PageSize={ps}"]

    # Fiery PPD options merged with extra_attributes and duplex override.
    merged_options = _merge_cups_options(preset, extra_attributes, duplex_override)
    for key, value in merged_options.items():
        if value:
            cmd += ["-o", f"{key}={value}"]

    # Free-text extra options always appended last
    for line in (preset.extra_lpr_options or "").splitlines():
        line = line.strip()
        if line:
            cmd += ["-o", line]

    cmd.append(pdf_path)
    logger.info("Sending to Fiery via IPP: %s", " ".join(cmd))

    if dry_run:
        return None

    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise CupsCommandError(
            exc.returncode, exc.cmd, output=exc.output, stderr=exc.stderr
        ) from exc


def get_fiery_transport() -> str:
    """Return the active Fiery routing transport ('api' or legacy 'cups')."""
    from django.conf import settings

    transport = (
        str(getattr(settings, "FIERY_TRANSPORT", "api") or "api").strip().lower()
    )
    if transport not in {"cups", "api"}:
        raise ValueError(
            f"Unsupported FIERY_TRANSPORT={transport!r}; expected 'cups' or 'api'."
        )
    return transport


_DUPLEX_TO_EF = {
    "duplex_long": "TopTop",
    "duplex_short": "TopBottom",
    "simplex": "False",
}


def build_cups_preset_from_spec(spec):
    """Build a preset-shaped adapter (CUPS options) from a resolved JobSpec.

    The CUPS fallback uses the same profile print settings and PaperStock media
    identity: duplex/color/copies, Fiery options, extra lpr options, queue,
    and catalog media attributes.  Fiery API-only pcmid is mapped to the Fiery
    PPD key ``EFPCMID`` for CUPS.
    """
    from types import SimpleNamespace

    print_spec = spec.print
    media = spec.media
    options: dict[str, str] = {}
    for key, value in (print_spec.fiery_options or {}).items():
        if value is None or str(value).strip() == "":
            continue
        text = str(value).strip()
        if text.upper().endswith("DEF"):
            continue
        options[str(key)] = text

    duplex = str(print_spec.duplex or "auto").strip().lower()
    if duplex in _DUPLEX_TO_EF:
        options["EFDuplex"] = _DUPLEX_TO_EF[duplex]
    color_mode = str(print_spec.color_mode or "auto").strip().lower()
    if color_mode == "color":
        options["EFColorMode"] = "CMYK"
    elif color_mode in {"bw", "black", "grayscale", "gray"}:
        options["EFColorMode"] = "Grayscale"

    if media is not None:
        has_stock_identity = bool(
            getattr(media, "paper_stock_id", None)
            or str(getattr(media, "paper_stock_key", "") or "").strip()
            or str(getattr(media, "paper_stock_name", "") or "").strip()
        )
        if has_stock_identity and not str(getattr(media, "pcmid", "") or "").strip():
            from apps.routing.fiery_api import FieryValidationError

            raise FieryValidationError(
                "JobSpec paper stock has no Fiery paper catalog pcmid; link a "
                "catalog entry before sending."
            )
        if media.pcmid:
            options["EFPCMID"] = str(media.pcmid)
        for source_attr, target in (
            ("media_type", "EFMediaType"),
            ("media_weight", "EFMediaWeight"),
            ("media_color", "EFMediaColor"),
            ("print_size", "EFPrintSize"),
        ):
            value = str(getattr(media, source_attr, "") or "").strip()
            if value and not value.upper().endswith("DEF"):
                options[target] = value

    name = print_spec.printer_profile_name or "JobSpec"
    return SimpleNamespace(
        name=name,
        printer_queue=print_spec.printer_queue or "fiery_hold",
        copies=max(1, int(print_spec.copies or 1)),
        fiery_options=options,
        extra_lpr_options=print_spec.extra_lpr_options or "",
        hold=bool(print_spec.hold),
    )


def _validate_spec_attributes(spec, attributes: dict[str, str]) -> None:
    """Validate mapped attributes against cached/live Fiery v4 properties."""
    from .properties import get_cached_fiery_properties, validate_fiery_attributes

    props = get_cached_fiery_properties()
    if not props:
        return
    errors = validate_fiery_attributes(attributes, props)
    if errors:
        from apps.routing.fiery_api import FieryValidationError

        raise FieryValidationError(
            "Fiery v4 property constraints rejected the JobSpec: " + "; ".join(errors)
        )


def send_to_fiery_api(
    pdf_path: str,
    preset,
    *,
    dry_run: bool = False,
    title: str = "",
    duplex_override: str | None = None,
    print_user: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    copies: int | None = None,
    extra_attributes: dict[str, str] | None = None,
    client=None,
    job_spec=None,
) -> dict:
    """Send *pdf_path* to the Fiery Hold queue via the Fiery REST API v5.

    Returns a dict containing ``transport``, ``fiery_job_id``, ``status``,
    ``queue``, ``elapsed_ms``, and ``warnings``.
    """
    from apps.routing.fiery_api import (
        FieryValidationError,
        _is_hold_override,
        _unwrap_attr_key,
        get_pooled_fiery_client,
        map_job_spec_to_fiery_attributes,
        map_preset_to_fiery_attributes,
    )

    effective_copies = copies if copies is not None else getattr(preset, "copies", 1)
    pcmid = None
    preset_id = None

    if job_spec is not None:
        effective_copies = (
            copies if copies is not None else getattr(job_spec.print, "copies", 1)
        )
        spec_sheet = sheet_size_pt or job_spec.sheet_size_pt
        attributes, warnings = map_job_spec_to_fiery_attributes(
            job_spec,
            pdf_path=pdf_path,
            sheet_size_pt=spec_sheet,
            copies=effective_copies,
            duplex_override=duplex_override,
        )
        pcmid = str(getattr(job_spec.media, "pcmid", "") or "").strip() or None
        preset_id = (
            str(getattr(job_spec.print, "fiery_preset_id", "") or "").strip() or None
        )
        if attributes.get("pcmid"):
            pcmid = pcmid or str(attributes.pop("pcmid")).strip()
        if not pcmid and (
            getattr(job_spec.media, "paper_stock_id", None)
            or str(getattr(job_spec.media, "paper_stock_key", "") or "").strip()
        ):
            from apps.routing.fiery_api import FieryValidationError

            raise FieryValidationError(
                "JobSpec paper stock "
                f"{getattr(job_spec.media, 'paper_stock_key', '') or job_spec.media.paper_stock_id!r} "
                "has no Fiery paper catalog pcmid; link a catalog entry before sending."
            )
        _validate_spec_attributes(job_spec, attributes)
    else:
        attributes, warnings = map_preset_to_fiery_attributes(
            preset,
            pdf_path=pdf_path,
            sheet_size_pt=sheet_size_pt,
            copies=effective_copies,
            duplex_override=duplex_override,
        )

    if print_user:
        extra_attributes = {"user name": print_user, **(extra_attributes or {})}

    if dry_run:
        if extra_attributes:
            for raw_key, raw_val in extra_attributes.items():
                key = _unwrap_attr_key(str(raw_key))
                if not key:
                    raise FieryValidationError(
                        "extra_attributes keys must be non-empty strings."
                    )
                if _is_hold_override(key, raw_val):
                    raise FieryValidationError(
                        f"submit_pdf_to_hold is Hold-only; disallowed attribute {key}={raw_val!r}."
                    )
                attributes[key] = str(raw_val)
        for warning in warnings:
            logger.warning("Fiery API preset mapping warning: %s", warning)
        logger.info(
            "Dry-run sending to Fiery API (Hold): title=%r user=%r attributes=%s",
            title,
            print_user,
            sorted(attributes.keys()),
        )
        return {
            "transport": "api",
            "dry_run": True,
            "fiery_job_id": None,
            "status": "dry_run",
            "queue": "hold",
            "elapsed_ms": 0.0,
            "warnings": warnings,
            "pcmid": pcmid,
            "preset": preset_id,
        }

    target_client = client if client is not None else get_pooled_fiery_client()
    if job_spec is not None:
        result = target_client.submit_pdf_to_hold(
            pdf_path,
            title=title,
            attributes=attributes,
            pcmid=pcmid,
            preset_id=preset_id,
            extra_attributes=extra_attributes,
        )
    else:
        result = target_client.submit_pdf_to_hold(
            pdf_path,
            title=title,
            preset=preset,
            sheet_size_pt=sheet_size_pt,
            copies=effective_copies,
            duplex_override=duplex_override,
            extra_attributes=extra_attributes,
        )

    for warning in result.warnings:
        logger.warning(
            "Fiery API submit warning (fiery_job_id=%s): %s",
            result.job_id,
            warning,
        )

    logger.info(
        "Sent to Fiery API (Hold): fiery_job_id=%s user=%r queue=%s status=%s elapsed_ms=%.2f",
        result.job_id,
        print_user,
        result.queue,
        result.status,
        result.elapsed_ms,
    )
    return {
        "transport": "api",
        "fiery_job_id": result.job_id,
        "status": result.status,
        "queue": result.queue,
        "elapsed_ms": result.elapsed_ms,
        "warnings": result.warnings,
    }


def send_to_fiery(
    pdf_path: str,
    preset,
    *,
    dry_run: bool = False,
    title: str = "",
    duplex_override: str | None = None,
    print_user: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    extra_attributes: dict[str, str] | None = None,
    via: str = "ipp",
    job_spec=None,
) -> dict | subprocess.CompletedProcess | None:
    """Dispatch PDF routing according to ``settings.FIERY_TRANSPORT``.

    - ``"cups"`` (default): preserves the existing ``lp`` (IPP) / ``lpr`` (LPD) path.
    - ``"api"``: sends to the Fiery Hold queue via Fiery REST API v5 and returns
      a dict including ``fiery_job_id``.

    When *job_spec* is supplied (PaperStock print preset + media snapshot),
    the API path maps attributes from it and the CUPS path uses an equivalent
    preset adapter built from it.
    """
    transport = get_fiery_transport()
    if transport == "api":
        return send_to_fiery_api(
            pdf_path,
            preset,
            dry_run=dry_run,
            title=title,
            duplex_override=duplex_override,
            print_user=print_user,
            sheet_size_pt=sheet_size_pt,
            extra_attributes=extra_attributes,
            job_spec=job_spec,
        )

    effective_preset = (
        build_cups_preset_from_spec(job_spec) if job_spec is not None else preset
    )
    if via == "lpr":
        return send_to_fiery_lpr(
            pdf_path,
            effective_preset,
            dry_run=dry_run,
            title=title,
            duplex_override=duplex_override,
            print_user=print_user,
            sheet_size_pt=sheet_size_pt,
            extra_attributes=extra_attributes,
        )

    return send_to_fiery_ipp(
        pdf_path,
        effective_preset.printer_queue,
        effective_preset,
        dry_run=dry_run,
        title=title,
        print_user=print_user,
        duplex_override=duplex_override,
        sheet_size_pt=sheet_size_pt,
        extra_attributes=extra_attributes,
    )


def check_fiery_health(preset=None) -> dict:
    """Check Fiery reachability for the configured ``FIERY_TRANSPORT``.

    When ``FIERY_TRANSPORT == "api"``, performs an unauthenticated
    ``GET /live/api/v5/status`` check (healthy when ``data.item.fiery == "running"``).
    When ``FIERY_TRANSPORT == "cups"``, delegates to CUPS queue checks.
    """
    transport = get_fiery_transport()
    if transport == "api":
        from apps.routing.fiery_api import FieryApiError, get_pooled_fiery_client

        client = get_pooled_fiery_client()
        try:
            payload = client.status()
        except FieryApiError as exc:
            return {
                "ok": False,
                "transport": "api",
                "message": str(exc),
            }

        item = (
            payload.get("data", {}).get("item", {})
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
            else {}
        )
        fiery_state = str(item.get("fiery") or "").strip()
        ok = fiery_state.lower() == "running"
        return {
            "ok": ok,
            "transport": "api",
            "fiery": fiery_state,
            "message": f"Fiery API status: {fiery_state or 'unknown'}.",
            "data": item,
        }

    if preset is not None:
        result = _test_cups_printer_connection(preset)
        return {**result, "transport": "cups"}

    if shutil.which("lpstat"):
        try:
            proc = subprocess.run(
                ["lpstat", "-r"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            msg = (proc.stdout or proc.stderr).strip() or "CUPS status checked."
            return {"ok": proc.returncode == 0, "transport": "cups", "message": msg}
        except Exception as exc:
            return {"ok": False, "transport": "cups", "message": str(exc)}

    return {
        "ok": False,
        "transport": "cups",
        "message": "lpstat is not available on this system.",
    }


def _test_cups_printer_connection(preset) -> dict:
    """Check CUPS queue reachability via lpstat/lp."""
    queue = preset.printer_queue.strip()
    if not queue:
        return {"ok": False, "message": "No printer queue configured."}

    # Use lpstat to query the specific queue without sending any data.
    if shutil.which("lpstat"):
        try:
            result = subprocess.run(
                ["lpstat", "-p", queue],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                status_line = (
                    result.stdout.strip().splitlines()[0]
                    if result.stdout.strip()
                    else f"printer {queue} is idle."
                )
                return {"ok": True, "message": status_line}
            else:
                err = (result.stderr or result.stdout).strip()
                return {
                    "ok": False,
                    "message": err or f"Queue '{queue}' not found or unreachable.",
                }
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": f"Timed out connecting to queue '{queue}'."}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    # Fall back to lp if lpstat is unavailable.
    if shutil.which("lp"):
        try:
            result = subprocess.run(
                ["lp", "-d", queue, "--", "/dev/null"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                return {
                    "ok": True,
                    "message": f"Queue '{queue}' accepted a test request.",
                }
            else:
                err = (result.stderr or result.stdout).strip()
                return {
                    "ok": False,
                    "message": err or f"Queue '{queue}' rejected the test request.",
                }
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": f"Timed out connecting to queue '{queue}'."}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    return {
        "ok": False,
        "message": "Neither lpstat nor lp is available on this system.",
    }


def test_printer_connection(preset) -> dict:
    """
    Check that the printer queue named in *preset* is reachable.

    When ``FIERY_TRANSPORT == "api"``, checks Fiery health via
    ``GET /live/api/v5/status``. Otherwise queries the CUPS queue via
    ``lpstat``/``lp``.

    Returns a dict with:
      ``ok``      – True if the target responded cleanly, False otherwise
      ``message`` – Human-readable result string
    """
    if get_fiery_transport() == "api":
        return check_fiery_health(preset)
    return _test_cups_printer_connection(preset)
