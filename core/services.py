"""Shared business-logic helpers used across multiple apps."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apps.jobs.models import PrintJob


def get_job_barcode_config(job: PrintJob) -> dict:
    """Return the barcode configuration for a PrintJob.

    Reads the persisted JobSpec snapshot first, then the job's product-option
    CutterProfile.

    Returns a dict with keys:
        barcode_value, barcode_x, barcode_y, barcode_width, barcode_height
    All positional values are float or None. ``barcode_x`` / ``barcode_y``
    are optional stored placement overrides (full block lower-left including
    quiet zones); imposition validates them against the Duplo zone and falls
    back to auto placement. ``barcode_width`` / ``barcode_height`` are kept
    for snapshot compatibility and ignored when drawing.
    """
    spec = getattr(job, "job_spec", None)
    if isinstance(spec, dict):
        geometry = spec.get("geometry")
        if isinstance(geometry, dict) and geometry:
            from apps.cutter.duplo_geometry import barcode_value_from_code

            def _f(key):
                value = geometry.get(key)
                return float(value) if value is not None else None

            return {
                "barcode_value": barcode_value_from_code(geometry.get("duplo_code")),
                "barcode_x": _f("barcode_x"),
                "barcode_y": _f("barcode_y"),
                "barcode_width": _f("barcode_width"),
                "barcode_height": _f("barcode_height"),
            }

    profile = job.effective_cutter_profile
    if profile is not None:
        from apps.cutter.duplo_geometry import profile_barcode_value

        return {
            "barcode_value": profile_barcode_value(profile),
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

    return {
        "barcode_value": None,
        "barcode_x": None,
        "barcode_y": None,
        "barcode_width": None,
        "barcode_height": None,
    }
