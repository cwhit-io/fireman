"""Immutable JobSpec resolution for the Ember print engine.

A derived product option pairs geometry (``CutterProfile``) with print/media
settings (the ``PaperStock`` print preset).  ``resolve_option_job_spec`` /
``resolve_product_job_spec`` (apps/impose/options.py) resolve those
relationships once, validate grid fit, cutter/stock sheet size, and live
Fiery v4 property constraints, and return a frozen snapshot suitable for
persisting on ``PrintJob.job_spec`` and replaying on resend/reprint.

The resolver is pure: it only reads the objects it is given (plus optional
property metadata) and never mutates the database. Geometry comes only from
the CutterProfile; print/media settings come only from the PaperStock.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

logger = logging.getLogger(__name__)

JOB_SPEC_VERSION = 1


class JobSpecError(ValueError):
    """The template pairing cannot be resolved into a valid JobSpec."""


@dataclass(frozen=True)
class CellRect:
    column: int
    row: int
    trim_left: float
    trim_bottom: float
    trim_width: float
    trim_height: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "row": self.row,
            "trim_left": self.trim_left,
            "trim_bottom": self.trim_bottom,
            "trim_width": self.trim_width,
            "trim_height": self.trim_height,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CellRect:
        return cls(
            column=int(data.get("column", 0)),
            row=int(data.get("row", 0)),
            trim_left=float(data.get("trim_left", 0.0)),
            trim_bottom=float(data.get("trim_bottom", 0.0)),
            trim_width=float(data.get("trim_width", 0.0)),
            trim_height=float(data.get("trim_height", 0.0)),
        )


@dataclass(frozen=True)
class GeometrySpec:
    """Immutable press geometry snapshot for a JobSpec.

    ``barcode_x`` / ``barcode_y`` (full block lower-left including 3 mm quiet
    zones, PDF points) are optional stored overrides. Imposition uses them
    only when the bars land inside the Duplo DC-646 zone (3–20 mm from the
    lead/top edge, 25–60 mm from the right edge) with the block clear of cell
    trim/artwork; otherwise it auto-places at bars right 25 mm from right and
    top 5 mm from lead, or refuses when clear lead waste is insufficient.
    ``barcode_width`` / ``barcode_height`` are legacy snapshot fields and are
    ignored for drawing (fixed Ember Code 39 spec).
    """

    sheet_width: float
    sheet_height: float
    cut_width: float | None
    cut_height: float | None
    bleed: float
    margin_top: float
    margin_right: float
    margin_bottom: float
    margin_left: float
    gutter_horizontal: float
    gutter_vertical: float
    columns: int
    rows: int
    cell_width: float
    cell_height: float
    cells: tuple[CellRect, ...]
    barcode_x: float | None
    barcode_y: float | None
    barcode_width: float
    barcode_height: float
    print_barcode: bool
    duplo_code: str
    crease_lines: tuple[Any, ...]
    slit_lines: tuple[Any, ...]
    perforation_lines: tuple[Any, ...]
    source: str = "cutter_profile"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sheet_width": self.sheet_width,
            "sheet_height": self.sheet_height,
            "cut_width": self.cut_width,
            "cut_height": self.cut_height,
            "bleed": self.bleed,
            "margin_top": self.margin_top,
            "margin_right": self.margin_right,
            "margin_bottom": self.margin_bottom,
            "margin_left": self.margin_left,
            "gutter_horizontal": self.gutter_horizontal,
            "gutter_vertical": self.gutter_vertical,
            "columns": self.columns,
            "rows": self.rows,
            "cell_width": self.cell_width,
            "cell_height": self.cell_height,
            "cells": [cell.to_dict() for cell in self.cells],
            "barcode_x": self.barcode_x,
            "barcode_y": self.barcode_y,
            "barcode_width": self.barcode_width,
            "barcode_height": self.barcode_height,
            "print_barcode": self.print_barcode,
            "duplo_code": self.duplo_code,
            "crease_lines": list(self.crease_lines),
            "slit_lines": list(self.slit_lines),
            "perforation_lines": list(self.perforation_lines),
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GeometrySpec:
        return cls(
            sheet_width=float(data.get("sheet_width", 0.0)),
            sheet_height=float(data.get("sheet_height", 0.0)),
            cut_width=_opt_float(data.get("cut_width")),
            cut_height=_opt_float(data.get("cut_height")),
            bleed=float(data.get("bleed", 0.0)),
            margin_top=float(data.get("margin_top", 0.0)),
            margin_right=float(data.get("margin_right", 0.0)),
            margin_bottom=float(data.get("margin_bottom", 0.0)),
            margin_left=float(data.get("margin_left", 0.0)),
            gutter_horizontal=float(data.get("gutter_horizontal", 0.0)),
            gutter_vertical=float(data.get("gutter_vertical", 0.0)),
            columns=int(data.get("columns", 1) or 1),
            rows=int(data.get("rows", 1) or 1),
            cell_width=float(data.get("cell_width", 0.0)),
            cell_height=float(data.get("cell_height", 0.0)),
            cells=tuple(
                CellRect.from_dict(cell)
                for cell in (data.get("cells") or [])
                if isinstance(cell, dict)
            ),
            barcode_x=_opt_float(data.get("barcode_x")),
            barcode_y=_opt_float(data.get("barcode_y")),
            barcode_width=float(data.get("barcode_width", 90.0)),
            barcode_height=float(data.get("barcode_height", 25.2)),
            print_barcode=bool(data.get("print_barcode", True)),
            duplo_code=str(data.get("duplo_code") or ""),
            crease_lines=tuple(data.get("crease_lines") or ()),
            slit_lines=tuple(data.get("slit_lines") or ()),
            perforation_lines=tuple(data.get("perforation_lines") or ()),
            source=str(data.get("source") or "snapshot"),
        )


@dataclass(frozen=True)
class MediaSpec:
    paper_stock_id: int | None = None
    paper_stock_key: str = ""
    paper_stock_name: str = ""
    kind: str = ""
    pcmid: str = ""
    catalog_name: str = ""
    media_type: str = ""
    media_weight: str = ""
    media_color: str = ""
    print_size: str = ""
    dimension: str = ""
    weight_gsm: float | None = None
    sheet_width_pt: float | None = None
    sheet_height_pt: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_stock_id": self.paper_stock_id,
            "paper_stock_key": self.paper_stock_key,
            "paper_stock_name": self.paper_stock_name,
            "kind": self.kind,
            "pcmid": self.pcmid,
            "catalog_name": self.catalog_name,
            "media_type": self.media_type,
            "media_weight": self.media_weight,
            "media_color": self.media_color,
            "print_size": self.print_size,
            "dimension": self.dimension,
            "weight_gsm": self.weight_gsm,
            "sheet_width_pt": self.sheet_width_pt,
            "sheet_height_pt": self.sheet_height_pt,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MediaSpec:
        return cls(
            paper_stock_id=_opt_int(data.get("paper_stock_id")),
            paper_stock_key=str(data.get("paper_stock_key") or ""),
            paper_stock_name=str(data.get("paper_stock_name") or ""),
            kind=str(data.get("kind") or ""),
            pcmid=str(data.get("pcmid") or ""),
            catalog_name=str(data.get("catalog_name") or ""),
            media_type=str(data.get("media_type") or ""),
            media_weight=str(data.get("media_weight") or ""),
            media_color=str(data.get("media_color") or ""),
            print_size=str(data.get("print_size") or ""),
            dimension=str(data.get("dimension") or ""),
            weight_gsm=_opt_float(data.get("weight_gsm")),
            sheet_width_pt=_opt_float(data.get("sheet_width_pt")),
            sheet_height_pt=_opt_float(data.get("sheet_height_pt")),
        )


@dataclass(frozen=True)
class PrintSpec:
    source: str = "none"
    printer_profile_id: int | None = None
    printer_profile_name: str = ""
    copies: int = 1
    duplex: str = "auto"
    color_mode: str = "auto"
    finishing: str = ""
    fiery_options: dict[str, Any] = field(default_factory=dict)
    extra_lpr_options: str = ""
    fiery_preset_id: str = ""
    printer_queue: str = ""
    hold: bool = False
    attributes: dict[str, str] = field(default_factory=dict)

    @property
    def has_target(self) -> bool:
        return self.source == "printer_profile"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "printer_profile_id": self.printer_profile_id,
            "printer_profile_name": self.printer_profile_name,
            "copies": self.copies,
            "duplex": self.duplex,
            "color_mode": self.color_mode,
            "finishing": self.finishing,
            "fiery_options": dict(self.fiery_options),
            "extra_lpr_options": self.extra_lpr_options,
            "fiery_preset_id": self.fiery_preset_id,
            "printer_queue": self.printer_queue,
            "hold": self.hold,
            "attributes": dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PrintSpec:
        raw_attrs = data.get("attributes")
        return cls(
            source=str(data.get("source") or "snapshot"),
            printer_profile_id=_opt_int(data.get("printer_profile_id")),
            printer_profile_name=str(data.get("printer_profile_name") or ""),
            copies=max(1, int(data.get("copies", 1) or 1)),
            duplex=str(data.get("duplex") or "auto"),
            color_mode=str(data.get("color_mode") or "auto"),
            finishing=str(data.get("finishing") or ""),
            fiery_options=dict(data.get("fiery_options") or {}),
            extra_lpr_options=str(data.get("extra_lpr_options") or ""),
            fiery_preset_id=str(data.get("fiery_preset_id") or ""),
            printer_queue=str(data.get("printer_queue") or ""),
            hold=bool(data.get("hold", False)),
            attributes={
                str(key): str(value)
                for key, value in (raw_attrs or {}).items()
                if value is not None
            },
        )


@dataclass(frozen=True)
class JobSpec:
    geometry: GeometrySpec
    media: MediaSpec
    print: PrintSpec
    template_id: int | None = None
    template_name: str = ""
    warnings: tuple[str, ...] = ()
    version: int = JOB_SPEC_VERSION

    @property
    def sheet_size_pt(self) -> tuple[float, float]:
        return (self.geometry.sheet_width, self.geometry.sheet_height)

    def with_warnings(self, extra: list[str] | tuple[str, ...]) -> JobSpec:
        merged = list(self.warnings)
        for item in extra:
            if item and item not in merged:
                merged.append(item)
        return replace(self, warnings=tuple(merged))

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "template_id": self.template_id,
            "template_name": self.template_name,
            "geometry": self.geometry.to_dict(),
            "media": self.media.to_dict(),
            "print": self.print.to_dict(),
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JobSpec:
        if not isinstance(data, dict) or not data.get("geometry"):
            raise JobSpecError("Invalid JobSpec snapshot.")
        return cls(
            geometry=GeometrySpec.from_dict(data.get("geometry") or {}),
            media=MediaSpec.from_dict(data.get("media") or {}),
            print=PrintSpec.from_dict(data.get("print") or {}),
            template_id=_opt_int(data.get("template_id")),
            template_name=str(data.get("template_name") or ""),
            warnings=tuple(str(w) for w in (data.get("warnings") or [])),
            version=int(data.get("version") or JOB_SPEC_VERSION),
        )


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _related(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    try:
        value = getattr(obj, name, None)
    except Exception:
        return None
    return value


def resolve_geometry(
    template: Any,
    *,
    validate_fit: bool = True,
    warn: bool = True,
) -> tuple[GeometrySpec, list[str]]:
    """Resolve press geometry from the target's paired CutterProfile.

    *template* is any imposition target exposing ``cutter_profile`` (see
    :func:`apps.impose.services.profile_imposition_target`).
    """
    profile = _related(template, "cutter_profile")
    if profile is None:
        ident = getattr(template, "name", None) or getattr(template, "pk", None)
        raise JobSpecError(f"Imposition target {ident!r} has no paired CutterProfile.")
    return resolve_profile_geometry(profile, validate_fit=validate_fit, warn=warn)


def resolve_profile_geometry(
    profile: Any,
    *,
    validate_fit: bool = True,
    warn: bool = True,
) -> tuple[GeometrySpec, list[str]]:
    """Resolve press geometry directly from a CutterProfile.

    Shared by template/JobSpec resolution, imposition, barcode stamping, and
    the Duplo codec so every runtime path uses the same geometry math.

    Dimensions come from the denormalized columns (authoritative since the
    Size drop). The ``sheet_size``/``cut_size`` FK fallback exists only for
    historical models in old migrations (impose 0024 runs at cutter 0005
    state, before the dimension columns exist); it is inert on live models,
    where those fields no longer exist.
    """
    warnings: list[str] = []
    if profile is None:
        raise JobSpecError("No CutterProfile is available for geometry.")

    sheet_dims = (
        _opt_float(getattr(profile, "sheet_width", None)),
        _opt_float(getattr(profile, "sheet_height", None)),
    )
    if sheet_dims[0] is None or sheet_dims[1] is None:
        # Historical-migration fallback only (see docstring).
        sheet = _related(profile, "sheet_size")
        sheet_dims = (
            (
                _opt_float(getattr(sheet, "width", None)),
                _opt_float(getattr(sheet, "height", None)),
            )
            if sheet is not None
            else (None, None)
        )
    cut_dims = (
        _opt_float(getattr(profile, "cut_width", None)),
        _opt_float(getattr(profile, "cut_height", None)),
    )
    if cut_dims[0] is None or cut_dims[1] is None:
        cut = _related(profile, "cut_size")
        cut_dims = (
            (
                _opt_float(getattr(cut, "width", None)),
                _opt_float(getattr(cut, "height", None)),
            )
            if cut is not None
            else (None, None)
        )
    if cut_dims == (None, None):
        cut_dims = None
    if sheet_dims[0] is None or sheet_dims[1] is None:
        raise JobSpecError("CutterProfile has no press sheet dimensions.")

    bleed = float(_opt_float(getattr(profile, "bleed", 0)) or 0.0)
    margin_top = float(_opt_float(getattr(profile, "margin_top", 0)) or 0.0)
    margin_right = float(_opt_float(getattr(profile, "margin_right", 0)) or 0.0)
    margin_bottom = float(_opt_float(getattr(profile, "margin_bottom", 0)) or 0.0)
    margin_left = float(_opt_float(getattr(profile, "margin_left", 0)) or 0.0)
    gutter_h = float(_opt_float(getattr(profile, "gutter_horizontal", 0)) or 0.0)
    gutter_v = float(_opt_float(getattr(profile, "gutter_vertical", 0)) or 0.0)
    columns = int(getattr(profile, "columns", 1) or 1)
    rows = int(getattr(profile, "rows", 1) or 1)
    barcode_x = _opt_float(getattr(profile, "barcode_x", None))
    barcode_y = _opt_float(getattr(profile, "barcode_y", None))
    barcode_width = float(_opt_float(getattr(profile, "barcode_width", None)) or 90.0)
    barcode_height = float(_opt_float(getattr(profile, "barcode_height", None)) or 25.2)
    print_barcode = bool(getattr(profile, "print_barcode", True))
    duplo_code = str(getattr(profile, "duplo_code", "") or "")
    crease_lines = tuple(getattr(profile, "crease_lines", None) or [])
    slit_lines = tuple(getattr(profile, "slit_lines", None) or [])
    perforation_lines = tuple(getattr(profile, "perforation_lines", None) or [])
    source = "cutter_profile"

    sheet_w, sheet_h = float(sheet_dims[0]), float(sheet_dims[1])
    if sheet_w <= 0 or sheet_h <= 0:
        raise JobSpecError("Sheet dimensions must be greater than zero.")
    if columns < 1 or rows < 1:
        raise JobSpecError("Template grid columns and rows must be at least 1.")

    cut_w = float(cut_dims[0]) if cut_dims else None
    cut_h = float(cut_dims[1]) if cut_dims else None
    if cut_w is not None and cut_w <= 0:
        raise JobSpecError("Cut width must be greater than zero.")
    if cut_h is not None and cut_h <= 0:
        raise JobSpecError("Cut height must be greater than zero.")

    if cut_w is not None and cut_h is not None:
        cell_w = cut_w + 2 * bleed
        cell_h = cut_h + 2 * bleed
        grid_w = columns * cell_w + max(0, columns - 1) * gutter_h
        grid_h = rows * cell_h + max(0, rows - 1) * gutter_v
        fits = grid_w <= sheet_w + 1e-6 and grid_h <= sheet_h + 1e-6
        if not fits:
            message = (
                f"Grid {columns}×{rows} at {cell_w:g}×{cell_h:g} pt "
                f"({grid_w:g}×{grid_h:g} pt with gutters) does not fit the "
                f"{sheet_w:g}×{sheet_h:g} pt sheet."
            )
            if validate_fit:
                raise JobSpecError(message)
            warnings.append(message)
        margins_zero = (
            margin_top == 0
            and margin_right == 0
            and margin_bottom == 0
            and margin_left == 0
        )
        if fits and margins_zero:
            margin_left = (sheet_w - grid_w) / 2
            margin_right = margin_left
            margin_top = (sheet_h - grid_h) / 2
            margin_bottom = margin_top
        elif fits:
            available_w = margin_left + grid_w + margin_right
            available_h = margin_top + grid_h + margin_bottom
            if available_w > sheet_w + 1e-6 or available_h > sheet_h + 1e-6:
                message = (
                    "CutterProfile margins plus the grid exceed the sheet; "
                    "centring the grid instead."
                )
                warnings.append(message)
                logger.warning("%s", message)
                margin_left = (sheet_w - grid_w) / 2
                margin_right = margin_left
                margin_top = (sheet_h - grid_h) / 2
                margin_bottom = margin_top
        else:
            margin_left = margin_right = margin_top = margin_bottom = 0.0
    else:
        usable_w = sheet_w - margin_left - margin_right - max(0, columns - 1) * gutter_h
        usable_h = sheet_h - margin_top - margin_bottom - max(0, rows - 1) * gutter_v
        cell_w = usable_w / columns
        cell_h = usable_h / rows
        if cell_w <= 0 or cell_h <= 0:
            message = "Sheet dimensions and margins/gutters leave no room for the grid."
            if validate_fit:
                raise JobSpecError(message)
            warnings.append(message)
            cell_w = cell_h = 0.0

    cells = tuple(
        CellRect(
            column=col,
            row=row,
            trim_left=margin_left + col * (cell_w + gutter_h) + bleed,
            trim_bottom=(
                sheet_h - margin_top - (row + 1) * cell_h - row * gutter_v + bleed
            ),
            trim_width=max(0.0, cell_w - 2 * bleed),
            trim_height=max(0.0, cell_h - 2 * bleed),
        )
        for row in range(rows)
        for col in range(columns)
    )

    geometry = GeometrySpec(
        sheet_width=sheet_w,
        sheet_height=sheet_h,
        cut_width=cut_w,
        cut_height=cut_h,
        bleed=bleed,
        margin_top=margin_top,
        margin_right=margin_right,
        margin_bottom=margin_bottom,
        margin_left=margin_left,
        gutter_horizontal=gutter_h,
        gutter_vertical=gutter_v,
        columns=columns,
        rows=rows,
        cell_width=cell_w,
        cell_height=cell_h,
        cells=cells,
        barcode_x=barcode_x,
        barcode_y=barcode_y,
        barcode_width=barcode_width,
        barcode_height=barcode_height,
        print_barcode=print_barcode,
        duplo_code=duplo_code,
        crease_lines=crease_lines,
        slit_lines=slit_lines,
        perforation_lines=perforation_lines,
        source=source,
    )
    return geometry, warnings


def _media_from_stock(stock: Any) -> MediaSpec:
    if stock is None:
        return MediaSpec()
    return MediaSpec(
        paper_stock_id=_opt_int(getattr(stock, "pk", None)),
        paper_stock_key=str(getattr(stock, "key", "") or ""),
        paper_stock_name=str(getattr(stock, "name", "") or ""),
        kind=str(getattr(stock, "kind", "") or ""),
        pcmid=str(getattr(stock, "fiery_pcmid", "") or ""),
        catalog_name=str(getattr(stock, "fiery_catalog_name", "") or ""),
        media_type=str(getattr(stock, "fiery_media_type", "") or ""),
        media_weight=str(getattr(stock, "fiery_media_weight", "") or ""),
        media_color=str(getattr(stock, "fiery_media_color", "") or ""),
        print_size=str(getattr(stock, "fiery_print_size", "") or ""),
        dimension=str(getattr(stock, "fiery_dimension", "") or ""),
        weight_gsm=_opt_float(getattr(stock, "fiery_weight_gsm", None)),
        sheet_width_pt=_opt_float(getattr(stock, "sheet_width", None)),
        sheet_height_pt=_opt_float(getattr(stock, "sheet_height", None)),
    )


def _print_spec_from_fields(
    obj: Any,
    *,
    source: str,
    profile_id: Any = None,
    profile_name: str = "",
    copies: Any = 1,
) -> PrintSpec:
    """Build a PrintSpec from any object carrying the print preset fields.

    Used by the PaperStock folded-preset path (the only print path since the
    PrinterProfile drop).
    """
    return PrintSpec(
        source=source,
        printer_profile_id=_opt_int(profile_id),
        printer_profile_name=str(profile_name or ""),
        copies=max(1, int(copies or 1)),
        duplex=str(getattr(obj, "duplex", "auto") or "auto"),
        color_mode=str(getattr(obj, "color_mode", "auto") or "auto"),
        finishing=str(getattr(obj, "finishing", "") or ""),
        fiery_options=dict(getattr(obj, "fiery_options", None) or {}),
        extra_lpr_options=str(getattr(obj, "extra_lpr_options", "") or ""),
        fiery_preset_id=str(getattr(obj, "fiery_preset_id", "") or ""),
        printer_queue=str(getattr(obj, "printer_queue", "") or ""),
        hold=bool(getattr(obj, "hold", False)),
    )


def print_spec_from_paper_stock(
    stock: Any, warnings: list[str] | None = None
) -> PrintSpec:
    """Build a PrintSpec from a PaperStock's folded print preset fields.

    This is the only print-resolution path since the PrinterProfile drop
    (lane G slice E): the stock's preset columns carry copies/duplex/color/
    finishing/Fiery options/queue/Hold.
    """
    if stock is None:
        if warnings is not None:
            warnings.append("No paper stock resolved; print preset unavailable.")
        return PrintSpec(source="none")
    return _print_spec_from_fields(
        stock,
        source="paper_stock",
        profile_name=str(getattr(stock, "name", "") or ""),
        copies=1,
    )


def _finalize_job_spec(
    spec: JobSpec,
    *,
    fiery_properties: Any = None,
    validate_fiery: bool = True,
) -> JobSpec:
    """Map Fiery attributes onto the spec's print settings and validate them."""
    from apps.routing.fiery_api import map_job_spec_to_fiery_attributes

    attributes, mapping_warnings = map_job_spec_to_fiery_attributes(
        spec,
        sheet_size_pt=(spec.geometry.sheet_width, spec.geometry.sheet_height),
    )
    spec = replace(
        spec,
        print=replace(spec.print, attributes=attributes),
    )
    if mapping_warnings:
        spec = spec.with_warnings(mapping_warnings)

    if validate_fiery:
        from apps.routing.properties import (
            get_cached_fiery_properties,
            validate_fiery_attributes,
        )

        props = (
            fiery_properties
            if fiery_properties is not None
            else get_cached_fiery_properties()
        )
        if props:
            errors = validate_fiery_attributes(attributes, props)
            if errors:
                raise JobSpecError(
                    "Fiery v4 property constraints rejected the JobSpec: "
                    + "; ".join(errors)
                )
    return spec


def _stock_sheet_dims(stock: Any) -> tuple[float, float] | None:
    """Press sheet (width, height) in points from a PaperStock's columns.

    Column-only since the Size drop; every migration that reaches this reader
    runs after the estimates 0005 column backfill.
    """
    width = _opt_float(getattr(stock, "sheet_width", None))
    height = _opt_float(getattr(stock, "sheet_height", None))
    if width is None or height is None:
        return None
    return (width, height)


def resolve_option_job_spec(
    *,
    cutter_profile: Any,
    paper_stock: Any = None,
    product_fiery_options: dict[str, Any] | None = None,
    template_name: str = "",
    fiery_properties: Any = None,
    validate_fiery: bool = True,
    warn: bool = True,
) -> JobSpec:
    """Resolve a derived product option (cutter profile + paper stock) into a JobSpec.

    Geometry comes from :func:`resolve_profile_geometry`, media from the
    PaperStock, and print settings from the PaperStock's folded print preset
    fields overridden by any ``product_fiery_options`` configured on the
    Product. Cutter/stock sheet-size agreement is validated with the same
    tolerance as template resolution.
    """
    if cutter_profile is None:
        raise JobSpecError("No CutterProfile is available for geometry.")
    geometry, warnings = resolve_profile_geometry(
        cutter_profile, validate_fit=True, warn=warn
    )

    if paper_stock is not None:
        pcmid = str(getattr(paper_stock, "fiery_pcmid", "") or "").strip()
        if not pcmid:
            raise JobSpecError(
                f"Paper stock {getattr(paper_stock, 'key', paper_stock)!r} is "
                "not linked to a Fiery paper catalog entry (pcmid). Link a "
                "catalog entry in the PaperStock admin before sending."
            )
        stock_dims = _stock_sheet_dims(paper_stock)
        if stock_dims is None:
            raise JobSpecError(
                f"Paper stock {getattr(paper_stock, 'key', paper_stock)!r} has no press sheet "
                "size and cannot be paired with cutter geometry."
            )
        # A physical press sheet matches in either orientation (180° rotation),
        # consistent with the orientation-normalized Product options.
        stock_sorted = sorted(stock_dims)
        cutter_sorted = sorted((geometry.sheet_width, geometry.sheet_height))
        if (
            abs(stock_sorted[0] - cutter_sorted[0]) > 0.01
            or abs(stock_sorted[1] - cutter_sorted[1]) > 0.01
        ):
            raise JobSpecError(
                f"Paper stock {getattr(paper_stock, 'key', paper_stock)!r} sheet size "
                f"{stock_dims[0]:g}×{stock_dims[1]:g} pt does not match cutter profile sheet "
                f"{geometry.sheet_width:g}×{geometry.sheet_height:g} pt."
            )
    else:
        warnings.append(
            "No paper stock resolved; media identity comes from profile options only."
        )

    media = _media_from_stock(paper_stock)
    print_spec = print_spec_from_paper_stock(paper_stock, warnings)

    if isinstance(product_fiery_options, dict) and product_fiery_options:
        merged_options = dict(print_spec.fiery_options)
        duplex = print_spec.duplex
        color_mode = print_spec.color_mode
        for raw_key, raw_val in product_fiery_options.items():
            if raw_val is None or str(raw_val).strip() == "":
                continue
            key = str(raw_key).strip()
            val = str(raw_val).strip()
            if not key:
                continue
            merged_options[key] = val
            # Sync structured duplex/color_mode so PaperStock defaults do not
            # overwrite a Product's explicit EFDuplex / EFColorMode override.
            if key == "EFDuplex":
                duplex_map = {
                    "false": "simplex",
                    "toptop": "duplex_long",
                    "topbottom": "duplex_short",
                }
                if val.lower() in duplex_map:
                    duplex = duplex_map[val.lower()]
            elif key == "EFColorMode":
                if val.lower() == "cmyk":
                    color_mode = "color"
                elif val.lower() in ("grayscale", "gray"):
                    color_mode = "bw"
        print_spec = replace(
            print_spec,
            fiery_options=merged_options,
            duplex=duplex,
            color_mode=color_mode,
        )

    spec = JobSpec(
        geometry=geometry,
        media=media,
        print=print_spec,
        template_id=None,
        template_name=str(template_name or ""),
        warnings=tuple(warnings),
    )
    return _finalize_job_spec(
        spec, fiery_properties=fiery_properties, validate_fiery=validate_fiery
    )


def job_spec_from_job(
    job: Any,
    *,
    use_snapshot: bool = True,
    fiery_properties: Any = None,
    validate_fiery: bool = True,
    warn: bool = True,
) -> JobSpec:
    """Return the persisted snapshot, or resolve one live from the job.

    Live resolution delegates to
    :func:`apps.jobs.services.resolve_job_spec_for_job`, which resolves the
    Option A product-option path (product + cutter profile + paper stock), so
    callers never inspect option presence themselves.
    """
    if use_snapshot:
        snapshot = getattr(job, "job_spec", None)
        if isinstance(snapshot, dict) and snapshot.get("geometry"):
            try:
                return JobSpec.from_dict(snapshot)
            except JobSpecError:
                logger.warning("Ignoring invalid JobSpec snapshot on job %s", job)

    from apps.jobs.services import resolve_job_spec_for_job

    try:
        return resolve_job_spec_for_job(
            job,
            fiery_properties=fiery_properties,
            validate_fiery=validate_fiery,
            warn=warn,
        )
    except ValueError as exc:
        raise JobSpecError(str(exc)) from None
