"""Option A curation plan + apply (Stage 1 follow-up; data only, no schema).

Implements the curation recommendations from the Option A audit
(``/tmp/optionA-curation-plan.md``) against the Stage 1 models:

- Archive the audit's test/duplicate/one-off CutterProfiles (id-based, with
  name verification and a job-history safety skip): ``active=False`` and
  unpublish the paired ImpositionTemplates. Rows are never deleted.
- Products: merge orientation-flipped duplicate Products (one active Product
  per orientation-normalized final size), set ``is_published`` from the
  published-Size match (0.01 in tolerance, orientation-normalized), fill NULL
  categories (published Size first, then majority template category, then
  ``infer_product_category_name``; ambiguous stays NULL with a warning),
  normalize dims-style names to the published Size name, and set
  ``default_cutter_profile``/``default_paper_stock`` only where unambiguous.
- PaperStock print presets: clone the sheet-class PrinterProfile preset onto
  active sheet stocks that have no mapped (non-debug) PrinterProfile, per the
  audit's PrinterProfile -> PaperStock mapping. Local pricing and the Fiery
  catalog identity columns are never touched; ``13x19 Text`` and
  ``Print to PDF (Debug)`` are never used as clone sources.

``build_curation_plan`` is pure read-only: it returns the exact changes that
``apply_curation_plan`` would write, so a dry-run never writes anything (not
even inside a rolled-back transaction) and a second run plans zero changes.
"""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from typing import Any

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import (
    ImpositionTemplate,
    Product,
    ProductCategory,
    Size,
)
from apps.impose.options import cutter_cut_dims, cutter_sheet_dims, stock_sheet_dims
from apps.impose.product_backfill import PRESET_FIELDS, is_debug_printer_profile
from apps.impose.template_sync import infer_product_category_name
from apps.jobs.models import PrintJob
from apps.routing.models import PrinterProfile

POINTS_PER_INCH = 72.0

# Product <-> published Size matching tolerance (audit gotcha 2: the Duplo
# works in mm, so stored points differ from nominal inches by ~0.002-0.005 in).
PUBLISHED_SIZE_TOLERANCE_IN = 0.01

# Audit section 1.5 archive list: profile id -> (expected name, reason).
# Id-based per the audit, but the name is verified before archiving so an id
# drift between environments skips with a warning instead of archiving the
# wrong row.
ARCHIVE_PROFILES: dict[int, tuple[str, str]] = {
    66: ("ss1", "test grid (CSV#62); 27-up 4x2 test cuts, no jobs"),
    67: ("ss2", "test grid (CSV#63); no jobs"),
    68: ("ss3", "test grid (CSV#64); near-duplicate of S13_4x6_9up_Bleed"),
    73: ("TestBiz", "test profile (CSV#250); near-dup of the 24-up business card"),
    72: ("The", "placeholder name (CSV#249); near-dup of the 11x17 tri-fold"),
    70: (
        "13x19 to 11x17 creased",
        "name contradicts geometry (CSV#247): cut size is 12x18, zero creases",
    ),
    69: ("BCSThankYou", "one-off event card (CSV#240); no jobs"),
    48: ("Give Light 2022", "2022 event one-off (CSV#27); sheet 12x17 has no stock"),
    44: ("Next Steps 2022", "2022 event one-off (CSV#18, CSV name 'Mailer')"),
    41: (
        "Qtr Bleed",
        "exact geometry duplicate of '9in card-crese' (id=59, CSV#5 == CSV#59)",
    ),
}

# Audit section 1.5 hide list. NOT applied: hiding from the picker needs a
# schema flag (e.g. hidden_from_picker) that this data-only command will not
# add. Reported as info so the runtime/UI lanes can pick it up.
HIDE_PROFILES: dict[int, str] = {
    52: "Bookmark Step 1",
    53: "Bookmark Step 2",
    49: "BookmarkLG",
    61: "Program Inserts",
    62: "Normal Letter (8.5x11)",
    3: "LTR_8.5x5.5_2up",
    59: "9in card-crese",
    54: "Crease Half - Booklet Cover",
    60: "Brochure Crease",
}

# Audit section 1.5 rename candidates. NOT applied: profile names feed the
# derived option labels and the Duplo re-import, so renaming is a shop
# decision. Reported as warnings.
RENAME_WARNING_PROFILES: dict[int, str] = {
    40: "name says S13_ but the press sheet is 12x18 (CSV#58 confirms 12x18)",
    58: "CSV#57 name is 'S13_6x9_4up_Bleed' but bleed=0; name/geometry mismatch",
    15: "name says 'Bleed' but bleed=0 (CSV#20)",
}

# Audit section 3: PrinterProfile -> PaperStock preset clone sources, keyed by
# orientation-normalized sheet size in inches (rounded to 2 dp). Stocks whose
# sheet class has no source are skipped with a warning. The unpaired
# '13x19 Text' and 'Print to PDF (Debug)' profiles are deliberately absent:
# they stay unpaired/flagged per the audit.
PRESET_CLONE_SOURCES: dict[tuple[float, float], str] = {
    (8.5, 11.0): "8.5x11",
    (11.0, 17.0): "Program Inserts",
    (12.0, 18.0): "12x18 Cover",
    (13.0, 19.0): "13x19 Cover",
}

_DIMS_NAME_RE = re.compile(r"^\s*[\d.]+\s*[×xX]\s*[\d.]+\s*(in)?\s*$")


def _norm_point_pair(width: Any, height: Any) -> tuple[Decimal, Decimal]:
    """Orientation-normalized (min, max) pair in points, exact."""
    pair = (Decimal(str(width)), Decimal(str(height)))
    return (min(pair), max(pair))


def _norm_inches(width: Any, height: Any) -> tuple[float, float]:
    """Orientation-normalized (min, max) pair in inches, rounded to 4 dp."""
    pair = (
        round(float(width) / POINTS_PER_INCH, 4),
        round(float(height) / POINTS_PER_INCH, 4),
    )
    return (min(pair), max(pair))


def _sheet_class_key(width: Any, height: Any) -> tuple[float, float]:
    """Orientation-normalized sheet size in inches, rounded to 2 dp."""
    pair = (
        round(float(width) / POINTS_PER_INCH, 2),
        round(float(height) / POINTS_PER_INCH, 2),
    )
    return (min(pair), max(pair))


def _close(a: float, b: float, tol: float = PUBLISHED_SIZE_TOLERANCE_IN) -> bool:
    return abs(a - b) <= tol


def _is_dims_like_name(name: str) -> bool:
    """True for raw dimension labels like '5.8281 × 8.268 in' or '11x8.5'."""
    return bool(_DIMS_NAME_RE.match(name or ""))


def _field_default(model: Any, field_name: str) -> Any:
    """The field's effective default ('' for blank CharFields without one)."""
    return model._meta.get_field(field_name).get_default()


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    return value


def _change(field: str, old: Any, new: Any, reason: str, *, to_id: Any = None) -> dict:
    change = {
        "field": field,
        "from": _json_value(old),
        "to": _json_value(new),
        "reason": reason,
    }
    if to_id is not None:
        change["to_id"] = to_id
    return change


# ── Archive plan ────────────────────────────────────────────────────────────


def plan_profile_archives() -> tuple[list[dict], list[dict], list[str]]:
    """Plan the audit's archive list.

    Returns (archives, template_unpublishes, warnings). Profiles that are
    missing, name-mismatched, or referenced by jobs are skipped with a
    warning and do not appear in ``archives``.
    """
    archives: list[dict] = []
    unpublishes: list[dict] = []
    warnings: list[str] = []
    for profile_id, (expected_name, reason) in sorted(ARCHIVE_PROFILES.items()):
        profile = CutterProfile.objects.filter(pk=profile_id).first()
        if profile is None:
            warnings.append(
                f"archive list id={profile_id} ({expected_name!r}) not found; skipped"
            )
            continue
        if profile.name != expected_name:
            warnings.append(
                f"archive list id={profile_id} is named {profile.name!r}, expected "
                f"{expected_name!r}; skipped (id drift guard)"
            )
            continue
        job_count = PrintJob.objects.filter(
            imposition_template__cutter_profile=profile
        ).count()
        if job_count:
            warnings.append(
                f"profile id={profile_id} {profile.name!r} has {job_count} job(s) "
                "referencing its template(s); skipped (history safety)"
            )
            continue
        entry = {
            "id": profile.pk,
            "name": profile.name,
            "duplo_code": profile.duplo_code,
            "reason": reason,
            "already_inactive": not profile.active,
            "changes": [],
        }
        if profile.active:
            entry["changes"].append(
                _change("active", True, False, f"archive: {reason}")
            )
        for template in ImpositionTemplate.objects.filter(cutter_profile=profile):
            if template.is_published:
                unpublishes.append(
                    {
                        "id": template.pk,
                        "name": template.name,
                        "profile_id": profile.pk,
                        "changes": [
                            _change(
                                "is_published",
                                True,
                                False,
                                f"paired profile {profile.name!r} archived",
                            )
                        ],
                    }
                )
        archives.append(entry)
    return archives, unpublishes, warnings


# ── Product plan ────────────────────────────────────────────────────────────


def _matching_published_sizes(
    product: Product, published_sizes: list[Size]
) -> list[Size]:
    """Published Sizes matching the product within tolerance (either orientation)."""
    target = _norm_inches(product.final_width, product.final_height)
    hits = []
    for size in published_sizes:
        candidate = _norm_inches(size.width, size.height)
        if all(_close(a, b) for a, b in zip(candidate, target, strict=True)):
            hits.append(size)
    return hits


def _resolve_product_category(
    size: Size | None,
    candidates: list[CutterProfile],
    template_by_profile: dict[int, ImpositionTemplate],
) -> tuple[ProductCategory | None, str]:
    """Deterministic category fill for a NULL-category product.

    Order (audit section 5 step 7): published Size category, then majority
    template category, then infer_product_category_name over the matching
    profile names. Ambiguous -> (None, ""); the caller warns.
    """
    if size is not None and size.category_id is not None:
        return size.category, f"published Size {size.pk} {size.name!r} category"

    template_categories = Counter(
        template_by_profile[p.pk].product_category_id
        for p in candidates
        if p.pk in template_by_profile
        and template_by_profile[p.pk].product_category_id is not None
    )
    if template_categories:
        top = template_categories.most_common()
        if len(top) == 1 or top[0][1] > top[1][1]:
            category_id = top[0][0]
            category = ProductCategory.objects.filter(pk=category_id).first()
            if category is not None:
                return category, "majority template category of matching profiles"

    inferred = Counter(
        name
        for name in (infer_product_category_name(p.name) for p in candidates)
        if name
    )
    if inferred:
        top = inferred.most_common()
        if len(top) == 1 or top[0][1] > top[1][1]:
            category = ProductCategory.objects.filter(name=top[0][0]).first()
            if category is not None:
                return category, "infer_product_category_name over profile names"
    return None, ""


def _template_default_stock(
    profile: CutterProfile,
    template_by_profile: dict[int, ImpositionTemplate],
    stocks: list[PaperStock],
) -> tuple[PaperStock | None, str]:
    """The paired template's default stock, verified against the profile sheet."""
    template = template_by_profile.get(profile.pk)
    if template is None:
        return None, ""
    stock_id = template.default_paper_stock_id
    if stock_id is None:
        return None, ""
    stock = next((s for s in stocks if s.pk == stock_id), None)
    if stock is None:
        return None, ""
    if stock_sheet_dims(stock) != cutter_sheet_dims(profile):
        return None, ""
    return stock, f"paired template {template.pk} {template.name!r} default stock"


def plan_products(
    archived_profile_ids: set[int],
) -> tuple[list[dict], list[dict], list[str], list[str]]:
    """Plan product merges/updates. Returns (merges, updates, warnings, info)."""
    warnings: list[str] = []
    info: list[str] = []
    merges: list[dict] = []
    updates: list[dict] = []

    published_sizes = list(Size.objects.filter(is_published=True).order_by("id"))
    profiles = list(
        CutterProfile.objects.select_related("cut_size", "sheet_size").order_by("id")
    )
    stocks = list(PaperStock.objects.filter(active=True).select_related("sheet_size"))
    templates = list(
        ImpositionTemplate.objects.select_related(
            "cutter_profile",
            "product_category",
            "paper_stock",
            "printer_profile__paper_stock",
        ).order_by("id")
    )
    template_by_profile: dict[int, ImpositionTemplate] = {}
    for template in templates:
        if template.cutter_profile_id is not None:
            template_by_profile.setdefault(template.cutter_profile_id, template)

    def is_active_profile(profile: CutterProfile) -> bool:
        return profile.active and profile.pk not in archived_profile_ids

    def matching_profiles(product: Product) -> list[CutterProfile]:
        """Active profiles whose cut dims equal the product's exact final dims.

        Mirrors derive_option_groups (exact orientation); the runtime lane owns
        orientation-normalized matching.
        """
        final = (product.final_width, product.final_height)
        return [
            profile
            for profile in profiles
            if is_active_profile(profile) and cutter_cut_dims(profile) == final
        ]

    def profiles_with_stocks(
        candidates: list[CutterProfile],
    ) -> list[CutterProfile]:
        """Candidates that pair with at least one active stock (derive an option)."""
        result = []
        for profile in candidates:
            sheet = cutter_sheet_dims(profile)
            if sheet is None:
                continue
            if any(stock_sheet_dims(stock) == sheet for stock in stocks):
                result.append(profile)
        return result

    products = list(Product.objects.select_related("category").order_by("id"))

    # ── Merge orientation-flipped duplicate products ──────────────────────
    groups: dict[tuple[Decimal, Decimal], list[Product]] = {}
    for product in products:
        key = _norm_point_pair(product.final_width, product.final_height)
        groups.setdefault(key, []).append(product)

    canonical_ids: set[int] = set()
    for key, group in sorted(groups.items()):
        active_members = [p for p in group if p.is_active]
        if len(active_members) <= 1:
            if active_members:
                canonical_ids.add(active_members[0].pk)
            else:
                warnings.append(
                    f"no active Product for final size group {key}; all "
                    f"{len(group)} product(s) inactive"
                )
            continue

        def canonical_key(product: Product) -> tuple:
            exact_published = any(
                size.width == product.final_width
                and size.height == product.final_height
                for size in published_sizes
            )
            candidates = matching_profiles(product)
            job_count = sum(
                PrintJob.objects.filter(imposition_template__cutter_profile=p).count()
                for p in candidates
            )
            return (
                exact_published,
                product.is_published,
                len(candidates),
                job_count,
                -product.pk,
            )

        canonical = max(active_members, key=canonical_key)
        canonical_ids.add(canonical.pk)
        for product in active_members:
            if product.pk == canonical.pk:
                continue
            changes = []
            if product.is_active:
                changes.append(
                    _change(
                        "is_active",
                        True,
                        False,
                        f"orientation-flipped duplicate of product "
                        f"{canonical.pk} ({canonical.name!r}); one Product per "
                        "final size",
                    )
                )
            if product.is_published:
                changes.append(
                    _change(
                        "is_published",
                        True,
                        False,
                        "deactivated duplicate product",
                    )
                )
            merges.append(
                {
                    "deactivated_id": product.pk,
                    "deactivated_name": product.name,
                    "canonical_id": canonical.pk,
                    "canonical_name": canonical.name,
                    "final_size": f"{key[0]}x{key[1]} pt",
                    "changes": changes,
                }
            )

    # ── Per-product updates (active canonical products) ───────────────────
    for product in products:
        if not product.is_active or product.pk not in canonical_ids:
            continue
        changes: list[dict] = []

        size_hits = _matching_published_sizes(product, published_sizes)
        if len(size_hits) > 1:
            warnings.append(
                f"product {product.pk} {product.name!r} matches multiple published "
                f"Sizes ({[s.pk for s in size_hits]}); using the lowest id"
            )
        size = size_hits[0] if size_hits else None

        # is_published follows the published-Size match (both directions).
        want_published = size is not None
        if product.is_published != want_published:
            reason = (
                f"matches published Size {size.pk} {size.name!r}"
                if want_published
                else "no published Size matches this final size"
            )
            changes.append(
                _change("is_published", product.is_published, want_published, reason)
            )

        # Name normalization: dims-style names take the published Size name.
        if (
            size is not None
            and _is_dims_like_name(product.name)
            and size.name != product.name
        ):
            changes.append(
                _change(
                    "name",
                    product.name,
                    size.name,
                    f"published Size {size.pk} is named {size.name!r}",
                )
            )

        # Category: fill NULL only, published Size first.
        if product.category_id is None:
            category, reason = _resolve_product_category(
                size, matching_profiles(product), template_by_profile
            )
            if category is not None:
                changes.append(
                    _change(
                        "category",
                        None,
                        category.name,
                        reason,
                        to_id=category.pk,
                    )
                )
            else:
                warnings.append(
                    f"product {product.pk} {product.name!r}: category left NULL "
                    "(ambiguous)"
                )

        # Defaults: only where unambiguous, only fill NULLs.
        candidates = matching_profiles(product)
        option_candidates = profiles_with_stocks(candidates)
        if product.default_cutter_profile_id is None:
            if len(option_candidates) == 1:
                profile = option_candidates[0]
                changes.append(
                    _change(
                        "default_cutter_profile",
                        None,
                        profile.name,
                        "only active profile with a matching stock for this final size",
                        to_id=profile.pk,
                    )
                )
            elif len(option_candidates) > 1:
                warnings.append(
                    f"product {product.pk} {product.name!r}: default cutter "
                    f"profile/paper stock left NULL ({len(option_candidates)} active "
                    "profiles with matching stocks; ambiguous)"
                )
            elif candidates:
                warnings.append(
                    f"product {product.pk} {product.name!r}: default left NULL "
                    "(active profiles have no matching paper stock)"
                )
            else:
                warnings.append(
                    f"product {product.pk} {product.name!r}: no active cutter "
                    "profiles match this final size"
                )
        if product.default_paper_stock_id is None:
            profile = None
            if product.default_cutter_profile_id is not None:
                profile = next(
                    (p for p in profiles if p.pk == product.default_cutter_profile_id),
                    None,
                )
            elif len(option_candidates) == 1:
                profile = option_candidates[0]
            if profile is not None:
                stock, stock_reason = _template_default_stock(
                    profile, template_by_profile, stocks
                )
                if stock is not None:
                    changes.append(
                        _change(
                            "default_paper_stock",
                            None,
                            stock.key,
                            stock_reason,
                            to_id=stock.pk,
                        )
                    )
                elif (
                    product.default_cutter_profile_id is not None
                    or len(option_candidates) == 1
                ):
                    info.append(
                        f"product {product.pk} {product.name!r}: default paper "
                        "stock left NULL (paired template has no unambiguous "
                        "default stock)"
                    )

        if changes:
            updates.append(
                {
                    "id": product.pk,
                    "name": product.name,
                    "final_size": product.label,
                    "changes": changes,
                }
            )

    return merges, updates, warnings, info


# ── PaperStock preset clone plan ────────────────────────────────────────────


def plan_stock_preset_clones() -> tuple[list[dict], list[str], list[str]]:
    """Plan sheet-class preset clones. Returns (clones, warnings, info)."""
    clones: list[dict] = []
    warnings: list[str] = []
    info: list[str] = []

    printer_profiles = list(PrinterProfile.objects.order_by("id"))
    by_name = {p.name: p for p in printer_profiles}

    def mapped_profile(stock: PaperStock) -> PrinterProfile | None:
        candidates = [
            p
            for p in printer_profiles
            if p.paper_stock_id == stock.pk and not is_debug_printer_profile(p)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda p: (not p.active, p.pk))
        return candidates[0]

    stocks = (
        PaperStock.objects.filter(active=True)
        .select_related("sheet_size")
        .order_by("id")
    )
    for stock in stocks:
        if stock.kind != PaperStock.Kind.SHEET:
            continue
        if mapped_profile(stock) is not None:
            continue  # already folded from its mapped PrinterProfile
        dims = stock_sheet_dims(stock)
        if dims is None:
            warnings.append(
                f"stock {stock.key!r} has no sheet dimensions; preset clone skipped"
            )
            continue
        source_name = PRESET_CLONE_SOURCES.get(_sheet_class_key(*dims))
        if source_name is None:
            warnings.append(
                f"stock {stock.key!r}: no sheet-class preset source for sheet "
                f"{_sheet_class_key(*dims)}; skipped"
            )
            continue
        source = by_name.get(source_name)
        if source is None or not source.active or is_debug_printer_profile(source):
            warnings.append(
                f"stock {stock.key!r}: clone source {source_name!r} missing, "
                "inactive, or debug; skipped"
            )
            continue

        new_values = {field: getattr(source, field) for field in PRESET_FIELDS}
        fiery_options = dict(source.fiery_options or {})
        adjustments: list[str] = []
        if fiery_options.get("InputSlot") == "Tray2":
            # Audit section 3: Tray2 is omnilux-specific; clones use AutoSelect.
            fiery_options["InputSlot"] = "AutoSelect"
            adjustments.append("InputSlot Tray2 -> AutoSelect (tray is stock-specific)")
        if stock.fiery_media_type and "EFMediaType" in fiery_options:
            if fiery_options["EFMediaType"] != stock.fiery_media_type:
                adjustments.append(
                    f"EFMediaType {fiery_options['EFMediaType']} -> "
                    f"{stock.fiery_media_type} (stock's own Fiery catalog value)"
                )
                fiery_options["EFMediaType"] = stock.fiery_media_type
        if stock.fiery_media_weight and "EFMediaWeight" in fiery_options:
            if fiery_options["EFMediaWeight"] != stock.fiery_media_weight:
                adjustments.append(
                    f"EFMediaWeight {fiery_options['EFMediaWeight']} -> "
                    f"{stock.fiery_media_weight} (stock's own Fiery catalog value)"
                )
                fiery_options["EFMediaWeight"] = stock.fiery_media_weight
        new_values["fiery_options"] = fiery_options

        changes = []
        for field in PRESET_FIELDS:
            old = getattr(stock, field)
            new = new_values[field]
            if old != new:
                changes.append(
                    _change(field, old, new, f"clone of PrinterProfile {source_name!r}")
                )
        if not changes:
            info.append(
                f"stock {stock.key!r}: preset already matches the {source_name!r} "
                "clone; no change"
            )
            continue

        # Safety: only clone onto untouched (field-default) presets. A stock
        # with hand-edited preset values and no mapped PrinterProfile is left
        # alone and flagged.
        untouched = all(
            getattr(stock, field) == _field_default(PaperStock, field)
            for field in PRESET_FIELDS
        )
        if not untouched:
            warnings.append(
                f"stock {stock.key!r} has custom preset values but no mapped "
                "PrinterProfile; left untouched (review manually)"
            )
            continue

        entry_warnings = []
        if not stock.fiery_pcmid:
            entry_warnings.append(
                "stock is not Fiery-synced (no pcmid): cloned preset carries the "
                f"{source_name!r} class media identity until the paper-catalog "
                "sync runs; review before printing"
            )
        clones.append(
            {
                "stock_id": stock.pk,
                "stock_key": stock.key,
                "stock_name": stock.name,
                "source_printer_profile": source_name,
                "source_printer_profile_id": source.pk,
                "adjustments": adjustments,
                "changes": changes,
                "warnings": entry_warnings,
            }
        )

    # Flag the deliberately unpaired profiles (audit section 3).
    for name in ("13x19 Text", "Print to PDF (Debug)"):
        profile = by_name.get(name)
        if profile is not None and profile.paper_stock_id is None:
            info.append(
                f"PrinterProfile {name!r} (id={profile.pk}) left unpaired "
                f"(needs_review={profile.needs_review}) per the audit"
            )
    return clones, warnings, info


# ── Top-level plan / apply ──────────────────────────────────────────────────


def build_curation_plan() -> dict:
    """Read-only curation plan: the exact changes --apply would write."""
    archives, unpublishes, archive_warnings = plan_profile_archives()
    # Every entry in archives is either planned for archiving or already
    # inactive; both count as archived for the product logic.
    archived_ids = {entry["id"] for entry in archives}
    merges, product_updates, product_warnings, product_info = plan_products(
        archived_ids
    )
    clones, stock_warnings, stock_info = plan_stock_preset_clones()

    warnings = [*archive_warnings, *product_warnings, *stock_warnings]
    info = [*product_info, *stock_info]

    # Informational: hide list and rename candidates are reported, not applied.
    for profile_id, name in sorted(HIDE_PROFILES.items()):
        profile = CutterProfile.objects.filter(pk=profile_id).first()
        if profile is not None:
            info.append(
                f"hide-list profile id={profile_id} {profile.name!r} not touched: "
                "hiding from the picker needs a schema flag (e.g. "
                "hidden_from_picker); decision pending with the runtime/UI lanes"
            )
        else:
            info.append(f"hide-list profile id={profile_id} ({name!r}) not found")
    for profile_id, reason in sorted(RENAME_WARNING_PROFILES.items()):
        profile = CutterProfile.objects.filter(pk=profile_id).first()
        if profile is not None:
            warnings.append(
                f"profile id={profile_id} {profile.name!r} name/geometry mismatch: "
                f"{reason}; not renamed (names feed option labels; shop decision)"
            )

    # Informational: template default stock != printer profile stock (audit
    # gotcha 12). Reported, not fixed (shop decision).
    for template in ImpositionTemplate.objects.select_related(
        "paper_stock", "printer_profile__paper_stock"
    ).order_by("id"):
        if (
            template.paper_stock_id is not None
            and template.printer_profile_id is not None
            and template.printer_profile.paper_stock_id is not None
            and template.paper_stock_id != template.printer_profile.paper_stock_id
        ):
            warnings.append(
                f"template {template.pk} {template.name!r}: default paper stock "
                f"{template.paper_stock.key!r} differs from its printer profile "
                f"stock {template.printer_profile.paper_stock.key!r} (audit gotcha "
                "12); not changed (shop decision)"
            )

    counts = {
        "profiles_to_archive": sum(1 for entry in archives if entry["changes"]),
        "profiles_already_inactive": sum(
            1 for entry in archives if entry["already_inactive"]
        ),
        "templates_to_unpublish": len(unpublishes),
        "products_to_deactivate": sum(1 for merge in merges if merge["changes"]),
        "products_to_update": len(product_updates),
        "product_field_changes": sum(
            len(update["changes"]) for update in product_updates
        ),
        "stock_presets_to_clone": len(clones),
        "warnings": len(warnings),
    }
    counts["total_changes"] = (
        counts["profiles_to_archive"]
        + counts["templates_to_unpublish"]
        + sum(len(merge["changes"]) for merge in merges)
        + counts["product_field_changes"]
        + sum(len(clone["changes"]) for clone in clones)
    )
    return {
        "dry_run": True,
        "archive_profiles": archives,
        "unpublish_templates": unpublishes,
        "product_merges": merges,
        "product_updates": product_updates,
        "stock_preset_clones": clones,
        "warnings": warnings,
        "info": info,
        "counts": counts,
    }


def apply_curation_plan(plan: dict) -> dict:
    """Write a plan built by build_curation_plan. Returns applied counts."""
    applied: Counter = Counter()

    for entry in plan["archive_profiles"]:
        fields = [c["field"] for c in entry["changes"]]
        if not fields:
            continue
        updated = CutterProfile.objects.filter(pk=entry["id"]).update(
            **{c["field"]: c["to"] for c in entry["changes"]}
        )
        applied["profiles_archived"] += updated

    for entry in plan["unpublish_templates"]:
        fields = [c["field"] for c in entry["changes"]]
        if not fields:
            continue
        updated = ImpositionTemplate.objects.filter(pk=entry["id"]).update(
            **{c["field"]: c["to"] for c in entry["changes"]}
        )
        applied["templates_unpublished"] += updated

    for merge in plan["product_merges"]:
        if not merge["changes"]:
            continue
        updated = Product.objects.filter(pk=merge["deactivated_id"]).update(
            **{c["field"]: c["to"] for c in merge["changes"]}
        )
        applied["products_deactivated"] += updated

    for update in plan["product_updates"]:
        values = {}
        for change in update["changes"]:
            field = change["field"]
            if "to_id" in change:
                values[f"{field}_id"] = change["to_id"]
            else:
                values[field] = change["to"]
        if not values:
            continue
        updated = Product.objects.filter(pk=update["id"]).update(**values)
        applied["products_updated"] += updated

    for clone in plan["stock_preset_clones"]:
        if not clone["changes"]:
            continue
        updated = PaperStock.objects.filter(pk=clone["stock_id"]).update(
            **{c["field"]: c["to"] for c in clone["changes"]}
        )
        applied["stock_presets_cloned"] += updated

    return dict(applied)


__all__ = [
    "ARCHIVE_PROFILES",
    "HIDE_PROFILES",
    "PRESET_CLONE_SOURCES",
    "RENAME_WARNING_PROFILES",
    "apply_curation_plan",
    "build_curation_plan",
]
