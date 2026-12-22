"""Immutable JobSpec resolution for the Ember print engine (Stage 2a).

A template pairs geometry (``CutterProfile``) with print/media settings
(``PrinterProfile`` + ``PaperStock``).  ``resolve_job_spec`` resolves those
relationships once, validates grid fit, cutter/stock sheet size, and live Fiery
v4 property constraints, and returns a frozen snapshot suitable for persisting
on ``PrintJob.job_spec`` and replaying on resend/reprint.

The resolver is pure: it only reads the objects it is given (plus optional
paper stock override / extra property metadata) and never mutates the database.
Legacy template scalar geometry and ``RoutingPreset`` rows remain fallbacks
only when the paired new models are null.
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
    legacy_routing_preset_id: int | None = None
    legacy_routing_preset_name: str = ""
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
        return self.source in {"printer_profile", "legacy_routing_preset"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "printer_profile_id": self.printer_profile_id,
            "printer_profile_name": self.printer_profile_name,
            "legacy_routing_preset_id": self.legacy_routing_preset_id,
            "legacy_routing_preset_name": self.legacy_routing_preset_name,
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
            legacy_routing_preset_id=_opt_int(data.get("legacy_routing_preset_id")),
            legacy_routing_preset_name=str(
                data.get("legacy_routing_preset_name") or ""
            ),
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


def _legacy_dims(template: Any, size_attr: str, width_attr: str, height_attr: str):
    size = _related(template, size_attr)
    if size is not None:
        width = _opt_float(getattr(size, "width", None))
        height = _opt_float(getattr(size, "height", None))
        if width is not None and height is not None:
            return width, height
    width = _opt_float(getattr(template, width_attr, None))
    height = _opt_float(getattr(template, height_attr, None))
    if width is not None and height is not None:
        return width, height
    return None


def resolve_geometry(
    template: Any,
    *,
    validate_fit: bool = True,
    warn: bool = True,
) -> tuple[GeometrySpec, list[str]]:
    """Resolve press geometry from the paired CutterProfile or legacy fields."""
    warnings: list[str] = []
    profile = _related(template, "cutter_profile")
    if profile is not None:
        source = "cutter_profile"
        sheet_dims = _legacy_dims(profile, "sheet_size", "sheet_width", "sheet_height")
        cut_dims = _legacy_dims(profile, "cut_size", "cut_width", "cut_height")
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
        barcode_width = float(
            _opt_float(getattr(profile, "barcode_width", None)) or 90.0
        )
        barcode_height = float(
            _opt_float(getattr(profile, "barcode_height", None)) or 25.2
        )
        print_barcode = bool(getattr(profile, "print_barcode", True))
        duplo_code = str(getattr(profile, "duplo_code", "") or "")
        crease_lines = tuple(getattr(profile, "crease_lines", None) or [])
        slit_lines = tuple(getattr(profile, "slit_lines", None) or [])
        perforation_lines = tuple(getattr(profile, "perforation_lines", None) or [])
    else:
        source = "legacy_template"
        if warn:
            ident = (
                getattr(template, "name", None)
                or getattr(template, "pk", None)
                or template
            )
            logger.warning(
                "Imposition template %r has no paired CutterProfile; falling back "
                "to legacy template geometry fields.",
                ident,
            )
            warnings.append(
                f"Template {ident!r} has no paired CutterProfile; using legacy geometry."
            )
        sheet_dims = _legacy_dims(template, "sheet_size", "sheet_width", "sheet_height")
        cut_dims = _legacy_dims(template, "cut_size", "cut_width", "cut_height")
        bleed = float(_opt_float(getattr(template, "bleed", 0)) or 0.0)
        margin_top = float(_opt_float(getattr(template, "margin_top", 0)) or 0.0)
        margin_right = float(_opt_float(getattr(template, "margin_right", 0)) or 0.0)
        margin_bottom = float(_opt_float(getattr(template, "margin_bottom", 0)) or 0.0)
        margin_left = float(_opt_float(getattr(template, "margin_left", 0)) or 0.0)
        gutter_h = 0.0
        gutter_v = 0.0
        columns = int(getattr(template, "columns", 1) or 1)
        rows = int(getattr(template, "rows", 1) or 1)
        program = _related(template, "cutter_program")
        bw = _opt_float(getattr(template, "barcode_width", None)) or 90.0
        bh = _opt_float(getattr(template, "barcode_height", None)) or 25.2
        if program is not None:
            duplo_code = str(getattr(program, "duplo_code", "") or "")
            barcode_x = _opt_float(getattr(program, "barcode_x", None))
            barcode_y = _opt_float(getattr(program, "barcode_y", None))
            if barcode_x is None:
                barcode_x = _opt_float(getattr(template, "barcode_x", None))
            if barcode_y is None:
                barcode_y = _opt_float(getattr(template, "barcode_y", None))
            bw = _opt_float(getattr(program, "barcode_width", None)) or bw
            bh = _opt_float(getattr(program, "barcode_height", None)) or bh
        else:
            duplo_code = ""
            barcode_x = _opt_float(getattr(template, "barcode_x", None))
            barcode_y = _opt_float(getattr(template, "barcode_y", None))
        barcode_width = float(bw)
        barcode_height = float(bh)
        print_barcode = bool(getattr(template, "print_barcode", True))
        crease_lines = ()
        slit_lines = ()
        perforation_lines = ()

    if sheet_dims is None:
        raise JobSpecError("Template has no press sheet dimensions.")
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
        if source == "legacy_template":
            # Legacy behaviour always centres the cut grid and ignores margins.
            margin_left = max(0.0, (sheet_w - grid_w) / 2)
            margin_right = margin_left
            margin_top = max(0.0, (sheet_h - grid_h) / 2)
            margin_bottom = margin_top
        else:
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


def _resolve_paper_stock(template: Any, override: Any) -> Any:
    if override is not None:
        if not hasattr(override, "key"):
            from apps.estimates.models import PaperStock

            stock = PaperStock.objects.filter(pk=override).first()
            if stock is None:
                raise JobSpecError(f"Paper stock {override!r} was not found.")
            return stock
        return override
    stock = _related(template, "paper_stock")
    if stock is not None:
        return stock
    profile = _related(template, "printer_profile")
    if profile is not None:
        return _related(profile, "paper_stock")
    return None


def _media_from_stock(stock: Any) -> MediaSpec:
    if stock is None:
        return MediaSpec()
    sheet_size = _related(stock, "sheet_size")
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
        sheet_width_pt=_opt_float(getattr(sheet_size, "width", None)),
        sheet_height_pt=_opt_float(getattr(sheet_size, "height", None)),
    )


def _duplex_from_options(options: dict | None) -> str:
    value = str((options or {}).get("EFDuplex", "") or "").strip()
    if value == "TopTop":
        return "duplex_long"
    if value == "TopBottom":
        return "duplex_short"
    if value.lower() in {"false", "simplex", "one-sided"}:
        return "simplex"
    return "auto"


def _color_mode_from_options(options: dict | None) -> str:
    value = str((options or {}).get("EFColorMode", "") or "").strip().lower()
    if value in {"grayscale", "gray", "bw", "black"}:
        return "bw"
    if value in {"cmyk", "rgb", "color"}:
        return "color"
    return "auto"


def _hold_for_queue(queue: str | None) -> bool:
    normalized = (queue or "").strip().lower()
    return normalized in {"fiery", "hold", "fiery_hold"} or "hold" in normalized


def _resolve_print(
    template: Any,
    routing_preset_override: Any,
    warnings: list[str],
) -> PrintSpec:
    profile = _related(template, "printer_profile")
    legacy_preset = routing_preset_override or _related(template, "routing_preset")

    if routing_preset_override is None and profile is not None:
        return PrintSpec(
            source="printer_profile",
            printer_profile_id=_opt_int(getattr(profile, "pk", None)),
            printer_profile_name=str(getattr(profile, "name", "") or ""),
            legacy_routing_preset_id=_opt_int(
                getattr(profile, "legacy_routing_preset_id", None)
            ),
            legacy_routing_preset_name=str(
                getattr(_related(profile, "legacy_routing_preset"), "name", "") or ""
            ),
            copies=max(1, int(getattr(profile, "copies", 1) or 1)),
            duplex=str(getattr(profile, "duplex", "auto") or "auto"),
            color_mode=str(getattr(profile, "color_mode", "auto") or "auto"),
            finishing=str(getattr(profile, "finishing", "") or ""),
            fiery_options=dict(getattr(profile, "fiery_options", None) or {}),
            extra_lpr_options=str(getattr(profile, "extra_lpr_options", "") or ""),
            fiery_preset_id=str(getattr(profile, "fiery_preset_id", "") or ""),
            printer_queue=str(getattr(profile, "printer_queue", "") or ""),
            hold=bool(getattr(profile, "hold", False)),
        )

    if legacy_preset is not None:
        options = dict(getattr(legacy_preset, "fiery_options", None) or {})
        queue = str(getattr(legacy_preset, "printer_queue", "") or "")
        if routing_preset_override is not None:
            warnings.append(
                "Using explicitly supplied legacy RoutingPreset override; "
                "PrinterProfile was bypassed."
            )
        elif profile is None:
            ident = getattr(template, "name", None) or getattr(template, "pk", None)
            logger.warning(
                "Imposition template %r has no paired PrinterProfile; falling back "
                "to legacy RoutingPreset %r.",
                ident,
                getattr(legacy_preset, "name", None),
            )
            warnings.append(
                f"Template {ident!r} has no PrinterProfile; using legacy RoutingPreset."
            )
        return PrintSpec(
            source="legacy_routing_preset",
            printer_profile_id=None,
            printer_profile_name="",
            legacy_routing_preset_id=_opt_int(getattr(legacy_preset, "pk", None)),
            legacy_routing_preset_name=str(getattr(legacy_preset, "name", "") or ""),
            copies=max(1, int(getattr(legacy_preset, "copies", 1) or 1)),
            duplex=_duplex_from_options(options),
            color_mode=_color_mode_from_options(options),
            finishing="",
            fiery_options=options,
            extra_lpr_options=str(
                getattr(legacy_preset, "extra_lpr_options", "") or ""
            ),
            fiery_preset_id="",
            printer_queue=queue,
            hold=_hold_for_queue(queue),
        )

    warnings.append("No PrinterProfile or legacy RoutingPreset is paired.")
    return PrintSpec(source="none")


def resolve_job_spec(
    template: Any,
    paper_stock_override: Any = None,
    *,
    routing_preset_override: Any = None,
    fiery_properties: Any = None,
    validate_fiery: bool = True,
    warn: bool = True,
) -> JobSpec:
    """Resolve *template* (+ optional stock override) into an immutable JobSpec.

    Validates CutterProfile grid fit, cutter/stock sheet-size agreement, and
    (when live v4 property metadata is supplied or cached) the mapped Fiery
    attribute constraints.
    """
    if template is None:
        raise JobSpecError("No imposition template is assigned.")
    geometry, warnings = resolve_geometry(template, validate_fit=True, warn=warn)

    stock = _resolve_paper_stock(template, paper_stock_override)
    if stock is not None:
        stock_sheet = _related(stock, "sheet_size")
        stock_w = _opt_float(getattr(stock_sheet, "width", None))
        stock_h = _opt_float(getattr(stock_sheet, "height", None))
        if stock_w is None or stock_h is None:
            raise JobSpecError(
                f"Paper stock {getattr(stock, 'key', stock)!r} has no press sheet "
                "size and cannot be paired with cutter geometry."
            )
        if (
            abs(stock_w - geometry.sheet_width) > 0.01
            or abs(stock_h - geometry.sheet_height) > 0.01
        ):
            raise JobSpecError(
                f"Paper stock {getattr(stock, 'key', stock)!r} sheet size "
                f"{stock_w:g}×{stock_h:g} pt does not match cutter profile sheet "
                f"{geometry.sheet_width:g}×{geometry.sheet_height:g} pt."
            )
    else:
        warnings.append(
            "No paper stock resolved; media identity comes from profile options only."
        )

    media = _media_from_stock(stock)
    print_spec = _resolve_print(template, routing_preset_override, warnings)

    spec = JobSpec(
        geometry=geometry,
        media=media,
        print=print_spec,
        template_id=_opt_int(getattr(template, "pk", None)),
        template_name=str(getattr(template, "name", "") or ""),
        warnings=tuple(warnings),
    )

    # Build and validate the Fiery attributes for the current pairing.
    from apps.routing.fiery_api import map_job_spec_to_fiery_attributes

    attributes, mapping_warnings = map_job_spec_to_fiery_attributes(
        spec,
        sheet_size_pt=(geometry.sheet_width, geometry.sheet_height),
    )
    spec = replace(
        spec,
        print=replace(print_spec, attributes=attributes),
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


def job_spec_from_job(
    job: Any,
    *,
    use_snapshot: bool = True,
    fiery_properties: Any = None,
    warn: bool = True,
) -> JobSpec:
    """Return the persisted snapshot, or resolve one from the job's template."""
    if use_snapshot:
        snapshot = getattr(job, "job_spec", None)
        if isinstance(snapshot, dict) and snapshot.get("geometry"):
            try:
                return JobSpec.from_dict(snapshot)
            except JobSpecError:
                logger.warning("Ignoring invalid JobSpec snapshot on job %s", job)

    template = _related(job, "imposition_template")
    if template is None:
        raise JobSpecError("Job has no imposition template.")

    # An explicitly different legacy RoutingPreset on the job is treated as an
    # intentional override of the template's paired PrinterProfile.
    override_preset = None
    job_preset = _related(job, "routing_preset")
    job_preset_id = getattr(job, "routing_preset_id", None)
    template_preset_id = getattr(template, "routing_preset_id", None)
    if (
        job_preset is not None
        and job_preset_id is not None
        and job_preset_id != template_preset_id
    ):
        override_preset = job_preset

    return resolve_job_spec(
        template,
        paper_stock_override=_related(job, "paper_stock"),
        routing_preset_override=override_preset,
        fiery_properties=fiery_properties,
        warn=warn,
    )
