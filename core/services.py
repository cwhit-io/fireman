"""Shared business-logic helpers used across multiple apps."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apps.jobs.models import PrintJob


def get_job_barcode_config(job: PrintJob) -> dict:
    """
    Returns the correct barcode configuration for a PrintJob.

    Reads the persisted JobSpec snapshot first, then the template's paired
    CutterProfile, and falls back to the legacy cutter program only when no
    CutterProfile is paired.

    Returns a dict with keys:
        barcode_value, barcode_x, barcode_y, barcode_width, barcode_height
    All positional values are float or None.
    """
    spec = getattr(job, "job_spec", None)
    if isinstance(spec, dict):
        geometry = spec.get("geometry")
        legacy_no_code = (
            isinstance(geometry, dict)
            and geometry.get("source") == "legacy_template"
            and not geometry.get("duplo_code")
            and getattr(job, "cutter_program_id", None)
        )
        if isinstance(geometry, dict) and geometry and not legacy_no_code:

            def _f(key):
                value = geometry.get(key)
                return float(value) if value is not None else None

            return {
                "barcode_value": str(geometry.get("duplo_code") or "") or None,
                "barcode_x": _f("barcode_x"),
                "barcode_y": _f("barcode_y"),
                "barcode_width": _f("barcode_width"),
                "barcode_height": _f("barcode_height"),
            }

    tmpl = job.imposition_template
    profile = None
    if tmpl and tmpl.cutter_profile_id:
        profile = tmpl.cutter_profile
    if profile is not None:
        return {
            "barcode_value": profile.duplo_code or None,
            "barcode_x": (
                float(profile.barcode_x) if profile.barcode_x is not None else None
            ),
            "barcode_y": (
                float(profile.barcode_y) if profile.barcode_y is not None else None
            ),
            "barcode_width": float(profile.barcode_width)
            if profile.barcode_width is not None
            else None,
            "barcode_height": float(profile.barcode_height)
            if profile.barcode_height is not None
            else None,
        }

    cp = None
    if tmpl and tmpl.cutter_program_id:
        cp = tmpl.cutter_program
    elif job.cutter_program_id:
        cp = job.cutter_program

    return {
        "barcode_value": cp.duplo_code if cp else None,
        "barcode_x": float(cp.barcode_x) if cp and cp.barcode_x is not None else None,
        "barcode_y": float(cp.barcode_y) if cp and cp.barcode_y is not None else None,
        "barcode_width": float(cp.barcode_width)
        if cp and cp.barcode_width is not None
        else None,
        "barcode_height": float(cp.barcode_height)
        if cp and cp.barcode_height is not None
        else None,
    }
