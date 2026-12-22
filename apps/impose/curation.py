"""Option A curation plan + apply (data only, no schema) — post-retirement.

Reads only Product, CutterProfile, PaperStock, ProductCategory (plus PrintJob
for the archive history check). The retired Size / ImpositionTemplate /
PrinterProfile inputs are gone; the steps that depended on them are skipped
with an info note so post-retirement re-runs report 0/no-op instead of
crashing.

- Archive the audit's test/duplicate/one-off CutterProfiles (id-based, with
  name verification and a job-history safety skip via PrintJob.cutter_profile):
  ``active=False``. Rows are never deleted.
- Products: merge orientation-flipped duplicate Products (one active Product
  per orientation-normalized final size), deactivate/unpublish active
  Products with zero derived options, fill NULL categories via
  ``infer_product_category_name`` over the matching profile names (ambiguous
  stays NULL with a warning), and set ``default_cutter_profile`` /
  ``default_paper_stock`` only where the derived options are unambiguous.
- Cutter profiles: deactivate active profiles that derive zero options (no
  active Product match in either cut orientation or no active PaperStock
  match in either sheet orientation), with job-history safety. All matching
  is orientation-normalized.
- Jobs: repoint PrintJob/MailMergeJob product FKs from deactivated duplicate
  Products to the active canonical Product (same orientation-normalized final
  size), keeping cutter_profile/paper_stock/JobSpec intact.
- PaperStock print presets: clone the sheet-class source stock's preset onto
  active sheet stocks whose preset fields are still at field defaults, with
  ``InputSlot=Tray2`` → ``AutoSelect`` and, for Fiery-synced stocks,
  ``EFMediaType`` / ``EFMediaWeight`` taken from the stock's own catalog
  columns. Local pricing and the Fiery catalog identity columns are never
  touched.

``build_curation_plan`` is pure read-only: it returns the exact changes that
``apply_curation_plan`` would write, so a dry-run never writes anything and a
second run plans zero changes.
"""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal
from typing import Any

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, ProductCategory
from apps.impose.options import (
    cutter_cut_dims,
    cutter_sheet_dims,
    derive_options,
    dims_match,
    normalized_dims,
    stock_sheet_dims,
)
from apps.impose.product_backfill import PRESET_FIELDS
from apps.impose.template_sync import infer_product_category_name
from apps.jobs.models import PrintJob
from apps.mailmerge.models import MailMergeJob

POINTS_PER_INCH = 72.0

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
# add. Reported as info so the shop can pick it up.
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

# Sheet-class preset clone sources, keyed by orientation-normalized sheet size
# in inches (rounded to 2 dp), valued by the source PaperStock key. These are
# the stocks that received the folded PrinterProfile presets before that table
# was retired; their preset fields are the class reference. Stocks whose sheet
# class has no source are skipped with a warning.
PRESET_CLONE_SOURCES: dict[tuple[float, float], str] = {
    (8.5, 11.0): "8.5x11-60-omnilux",
    (11.0, 17.0): "11x17-60-omnilux",
    (12.0, 18.0): "12x18-80-blazer-cover",
    (13.0, 19.0): "13x19-130-finch-cover",
}

_DIMS_NAME_RE = re.compile(r"^\s*[\d.]+\s*[×xX]\s*[\d.]+\s*(in)?\s*$")


def _norm_point_pair(width: Any, height: Any) -> tuple[Decimal, Decimal]:
    """Orientation-normalized (min, max) pair in points, exact."""
    pair = (Decimal(str(width)), Decimal(str(height)))
    return (min(pair), max(pair))


def _sheet_class_key(width: Any, height: Any) -> tuple[float, float]:
    """Orientation-normalized sheet size in inches, rounded to 2 dp."""
    pair = (
        round(float(width) / POINTS_PER_INCH, 2),
        round(float(height) / POINTS_PER_INCH, 2),
    )
    return (min(pair), max(pair))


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


def plan_profile_archives() -> tuple[list[dict], list[str]]:
    """Plan the audit's archive list. Returns (archives, warnings).

    Profiles that are missing, name-mismatched, or referenced by jobs are
    skipped with a warning and do not appear in ``archives``.
    """
    archives: list[dict] = []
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
        job_count = PrintJob.objects.filter(cutter_profile=profile).count()
        if job_count:
            warnings.append(
                f"profile id={profile_id} {profile.name!r} has {job_count} job(s) "
                "referencing it; skipped (history safety)"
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
        archives.append(entry)
    return archives, warnings


# ── Product plan ────────────────────────────────────────────────────────────


def plan_products(
    archived_profile_ids: set[int],
) -> tuple[list[dict], list[dict], list[str], list[str]]:
    """Plan product merges/updates. Returns (merges, updates, warnings, info)."""
    warnings: list[str] = []
    info: list[str] = []
    merges: list[dict] = []
    updates: list[dict] = []

    info.append(
        "published-flag and name normalization from Size rows skipped "
        "(Size retired); current product values kept"
    )

    profiles = list(CutterProfile.objects.order_by("id"))
    stocks = list(
        PaperStock.objects.filter(active=True).exclude(fiery_pcmid="").order_by("id")
    )

    def is_active_profile(profile: CutterProfile) -> bool:
        return profile.active and profile.pk not in archived_profile_ids

    active_profiles = [profile for profile in profiles if is_active_profile(profile)]

    def matching_profiles(product: Product) -> list[CutterProfile]:
        """Active profiles whose cut dims match the final dims either way."""
        final = (product.final_width, product.final_height)
        return [
            profile
            for profile in active_profiles
            if dims_match(cutter_cut_dims(profile), final)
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
            if any(dims_match(stock_sheet_dims(stock), sheet) for stock in stocks):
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
            candidates = matching_profiles(product)
            job_count = sum(
                PrintJob.objects.filter(cutter_profile=p).count() for p in candidates
            )
            return (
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

        # Category: fill NULL only, inferred from the matching profile names.
        if product.category_id is None:
            candidates = matching_profiles(product)
            inferred = Counter(
                name
                for name in (infer_product_category_name(p.name) for p in candidates)
                if name
            )
            category = None
            if inferred:
                top = inferred.most_common()
                if len(top) == 1 or top[0][1] > top[1][1]:
                    category = ProductCategory.objects.filter(name=top[0][0]).first()
            if category is not None:
                changes.append(
                    _change(
                        "category",
                        None,
                        category.name,
                        "infer_product_category_name over profile names",
                        to_id=category.pk,
                    )
                )
            else:
                warnings.append(
                    f"product {product.pk} {product.name!r}: category left NULL "
                    "(ambiguous)"
                )

        # Defaults: only where unambiguous, only fill NULLs.
        options = derive_options(product, profiles=active_profiles, stocks=stocks)
        candidates = matching_profiles(product)
        option_candidates = profiles_with_stocks(candidates)
        if product.default_cutter_profile_id is None:
            distinct_profiles = {opt.cutter_profile_id for opt in options}
            if len(distinct_profiles) == 1:
                profile_pk = next(iter(distinct_profiles))
                profile = next(p for p in profiles if p.pk == profile_pk)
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
            stock = None
            if len(options) == 1:
                stock = PaperStock.objects.filter(pk=options[0].paper_stock_id).first()
            elif product.default_cutter_profile_id is not None:
                profile_options = [
                    opt
                    for opt in options
                    if opt.cutter_profile_id == product.default_cutter_profile_id
                ]
                if len(profile_options) == 1:
                    stock = PaperStock.objects.filter(
                        pk=profile_options[0].paper_stock_id
                    ).first()
            if stock is not None:
                changes.append(
                    _change(
                        "default_paper_stock",
                        None,
                        stock.key,
                        "only unambiguous derived option stock for this product",
                        to_id=stock.pk,
                    )
                )
            elif options:
                info.append(
                    f"product {product.pk} {product.name!r}: default paper "
                    "stock left NULL (multiple derived option stocks; ambiguous)"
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


# ── Zero-option products / orphan profiles / job repoints ───────────────────


def plan_zero_option_products(
    archived_profile_ids: set[int],
    *,
    excluded_product_ids: set[int] | None = None,
) -> tuple[list[dict], list[str], list[str]]:
    """Plan deactivation of active Products that derive zero options.

    Uses orientation-normalized cut/sheet matching after excluding profiles
    already planned for archiving and Products already planned for duplicate
    deactivation. Returns ``(entries, warnings, info)``.
    """
    excluded = excluded_product_ids or set()
    warnings: list[str] = []
    info: list[str] = []
    entries: list[dict] = []
    profiles = [
        profile
        for profile in CutterProfile.objects.order_by("id")
        if profile.active and profile.pk not in archived_profile_ids
    ]
    stocks = list(
        PaperStock.objects.filter(active=True).exclude(fiery_pcmid="").order_by("id")
    )
    products = (
        Product.objects.filter(is_active=True).exclude(pk__in=excluded).order_by("id")
    )
    for product in products:
        options = derive_options(product, profiles=profiles, stocks=stocks)
        if options:
            continue
        changes: list[dict] = []
        if product.is_active:
            changes.append(
                _change(
                    "is_active",
                    True,
                    False,
                    "zero derived options (no active cutter profile x paper "
                    "stock pair in either orientation)",
                )
            )
        if product.is_published:
            changes.append(
                _change(
                    "is_published",
                    True,
                    False,
                    "zero-option product is deactivated and unpublished",
                )
            )
        entries.append(
            {
                "id": product.pk,
                "name": product.name,
                "final_size": product.label,
                "reason": "zero derived options",
                "changes": changes,
            }
        )
    if entries:
        info.append(
            f"{len(entries)} active product(s) derive zero options and are "
            "planned for deactivation/unpublish"
        )
    return entries, warnings, info


def plan_zero_option_profiles(
    archived_profile_ids: set[int],
    *,
    deactivated_product_ids: set[int] | None = None,
) -> tuple[list[dict], list[str], list[str]]:
    """Plan deactivation of active CutterProfiles that derive zero options.

    A dimension-bearing profile is kept only when an active (remaining)
    Product matches its cut size in either orientation and an active
    PaperStock matches its sheet size in either orientation. Profiles
    referenced by a job are skipped for history safety.
    """
    deactivated = deactivated_product_ids or set()
    warnings: list[str] = []
    info: list[str] = []
    entries: list[dict] = []
    active_products = list(
        Product.objects.filter(is_active=True)
        .exclude(pk__in=deactivated)
        .order_by("id")
    )
    product_norms = {
        normalized_dims((product.final_width, product.final_height))
        for product in active_products
    }
    stocks = list(
        PaperStock.objects.filter(active=True).exclude(fiery_pcmid="").order_by("id")
    )
    stock_norms = {normalized_dims(stock_sheet_dims(stock)) for stock in stocks}
    for profile in CutterProfile.objects.filter(active=True).order_by("id"):
        if profile.pk in archived_profile_ids:
            continue
        cut_dims = cutter_cut_dims(profile)
        sheet_dims = cutter_sheet_dims(profile)
        if cut_dims is None or sheet_dims is None:
            continue
        cut_norm = normalized_dims(cut_dims)
        sheet_norm = normalized_dims(sheet_dims)
        if cut_norm in product_norms and sheet_norm in stock_norms:
            continue
        job_count = PrintJob.objects.filter(cutter_profile=profile).count()
        mailmerge_job_count = MailMergeJob.objects.filter(
            cutter_profile=profile
        ).count()
        if job_count or mailmerge_job_count:
            warnings.append(
                f"profile id={profile.pk} {profile.name!r} derives zero options "
                f"but is referenced by {job_count} print job(s) and "
                f"{mailmerge_job_count} mail-merge job(s); skipped (history "
                "safety)"
            )
            continue
        entries.append(
            {
                "id": profile.pk,
                "name": profile.name,
                "duplo_code": profile.duplo_code,
                "reason": "zero derived options (no active product/stock match)",
                "already_inactive": not profile.active,
                "changes": [
                    _change(
                        "active",
                        True,
                        False,
                        "zero derived options (no active product match in "
                        "either cut orientation or no active stock match in "
                        "either sheet orientation)",
                    )
                ],
            }
        )
    if entries:
        info.append(
            f"{len(entries)} active profile(s) derive zero options and are "
            "planned for deactivation"
        )
    return entries, warnings, info


def _job_repoint_entries(job_model, job_label: str, canonical_map: dict[int, int]):
    entries = []
    for job in job_model.objects.filter(product_id__in=canonical_map.keys()).order_by(
        "pk"
    ):
        from_id = job.product_id
        to_id = canonical_map[from_id]
        if from_id == to_id:
            continue
        entries.append(
            {
                "model": job_label,
                "job_id": job.pk,
                "from_product_id": from_id,
                "to_product_id": to_id,
                "reason": (
                    "product FK repointed from deactivated duplicate Product "
                    "to active canonical Product (orientation-normalized final "
                    "size)"
                ),
                "changes": [
                    _change(
                        "product",
                        from_id,
                        to_id,
                        "repoint off deactivated duplicate Product",
                        to_id=to_id,
                    )
                ],
            }
        )
    return entries


def plan_job_product_repoints(
    archived_profile_ids: set[int],
) -> tuple[list[dict], list[str]]:
    """Plan product FK repoints for jobs on deactivated duplicate Products."""
    warnings: list[str] = []
    profiles = [
        profile
        for profile in CutterProfile.objects.order_by("id")
        if profile.active and profile.pk not in archived_profile_ids
    ]
    products = list(Product.objects.order_by("id"))
    groups: dict[tuple[Decimal, Decimal], list[Product]] = {}
    for product in products:
        key = _norm_point_pair(product.final_width, product.final_height)
        groups.setdefault(key, []).append(product)

    def canonical_key(product: Product) -> tuple:
        final = (product.final_width, product.final_height)
        candidates = [
            profile
            for profile in profiles
            if dims_match(cutter_cut_dims(profile), final)
        ]
        job_count = sum(
            PrintJob.objects.filter(cutter_profile=p).count() for p in candidates
        )
        return (
            product.is_published,
            len(candidates),
            job_count,
            -product.pk,
        )

    canonical_map: dict[int, int] = {}
    for _key, group in sorted(groups.items()):
        active_members = [p for p in group if p.is_active]
        if not active_members:
            continue
        canonical = max(active_members, key=canonical_key)
        for product in group:
            if product.pk != canonical.pk:
                canonical_map[product.pk] = canonical.pk

    entries = [
        *_job_repoint_entries(PrintJob, "PrintJob", canonical_map),
        *_job_repoint_entries(MailMergeJob, "MailMergeJob", canonical_map),
    ]
    return entries, warnings


# ── PaperStock preset clone plan ────────────────────────────────────────────


def plan_stock_preset_clones() -> tuple[list[dict], list[str], list[str]]:
    """Plan sheet-class preset clones. Returns (clones, warnings, info).

    Sources are the PaperStocks that received the folded PrinterProfile
    presets before that table was retired (see PRESET_CLONE_SOURCES). Only
    stocks whose preset fields are still at field defaults are cloned onto;
    stocks with existing (folded, cloned, or hand-edited) presets are left
    untouched so re-runs are no-ops.
    """
    clones: list[dict] = []
    warnings: list[str] = []
    info: list[str] = []

    stocks = list(
        PaperStock.objects.filter(active=True).exclude(fiery_pcmid="").order_by("id")
    )
    by_key = {stock.key: stock for stock in stocks}
    skipped_existing = 0

    for stock in stocks:
        if stock.kind != PaperStock.Kind.SHEET:
            continue
        untouched = all(
            getattr(stock, field) == _field_default(PaperStock, field)
            for field in PRESET_FIELDS
        )
        if not untouched:
            skipped_existing += 1
            continue
        dims = stock_sheet_dims(stock)
        if dims is None:
            warnings.append(
                f"stock {stock.key!r} has no sheet dimensions; preset clone skipped"
            )
            continue
        source_key = PRESET_CLONE_SOURCES.get(_sheet_class_key(*dims))
        if source_key is None:
            warnings.append(
                f"stock {stock.key!r}: no sheet-class preset source for sheet "
                f"{_sheet_class_key(*dims)}; skipped"
            )
            continue
        source = by_key.get(source_key)
        if source is None or not source.active:
            warnings.append(
                f"stock {stock.key!r}: clone source {source_key!r} missing or "
                "inactive; skipped"
            )
            continue
        if source.pk == stock.pk:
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
                    _change(field, old, new, f"clone of stock {source_key!r} preset")
                )
        if not changes:
            info.append(
                f"stock {stock.key!r}: preset already matches the {source_key!r} "
                "clone; no change"
            )
            continue

        entry_warnings = []
        if not stock.fiery_pcmid or not stock.fiery_synced_at:
            entry_warnings.append(
                "stock is not Fiery-synced (no synced catalog identity): cloned preset carries the "
                f"{source_key!r} class media identity until the paper-catalog "
                "sync runs; review before printing"
            )
        clones.append(
            {
                "stock_id": stock.pk,
                "stock_key": stock.key,
                "stock_name": stock.name,
                "source_stock_key": source_key,
                "adjustments": adjustments,
                "changes": changes,
                "warnings": entry_warnings,
            }
        )

    if skipped_existing:
        info.append(
            f"{skipped_existing} active sheet stock(s) already carry preset "
            "values (folded, cloned, or hand-edited); left untouched"
        )
    return clones, warnings, info


# ── Top-level plan / apply ──────────────────────────────────────────────────


def build_curation_plan() -> dict:
    """Read-only curation plan: the exact changes --apply would write."""
    archives, archive_warnings = plan_profile_archives()
    # Every entry in archives is either planned for archiving or already
    # inactive; both count as archived for the product logic.
    archived_ids = {entry["id"] for entry in archives}
    merges, product_updates, product_warnings, product_info = plan_products(
        archived_ids
    )
    merged_deactivated_ids = {
        merge["deactivated_id"] for merge in merges if merge["changes"]
    }
    zero_products, zero_product_warnings, zero_product_info = plan_zero_option_products(
        archived_ids, excluded_product_ids=merged_deactivated_ids
    )
    zero_product_ids = {entry["id"] for entry in zero_products if entry["changes"]}
    orphan_profiles, orphan_profile_warnings, orphan_profile_info = (
        plan_zero_option_profiles(
            archived_ids,
            deactivated_product_ids=merged_deactivated_ids | zero_product_ids,
        )
    )
    job_repoints, job_repoint_warnings = plan_job_product_repoints(archived_ids)
    clones, stock_warnings, stock_info = plan_stock_preset_clones()

    warnings = [
        *archive_warnings,
        *product_warnings,
        *zero_product_warnings,
        *orphan_profile_warnings,
        *job_repoint_warnings,
        *stock_warnings,
    ]
    info = [
        *product_info,
        *zero_product_info,
        *orphan_profile_info,
        *stock_info,
    ]

    # Informational: hide list and rename candidates are reported, not applied.
    orphan_ids = {entry["id"] for entry in orphan_profiles if entry["changes"]}
    for profile_id, name in sorted(HIDE_PROFILES.items()):
        profile = CutterProfile.objects.filter(pk=profile_id).first()
        if profile is not None and profile_id in orphan_ids:
            info.append(
                f"hide-list profile id={profile_id} {profile.name!r} derives "
                "zero options; planned for deactivation"
            )
        elif profile is not None:
            info.append(
                f"hide-list profile id={profile_id} {profile.name!r} not touched: "
                "hiding from the picker needs a schema flag (e.g. "
                "hidden_from_picker); decision pending with the shop"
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

    counts = {
        "profiles_to_archive": sum(1 for entry in archives if entry["changes"]),
        "profiles_already_inactive": sum(
            1 for entry in archives if entry["already_inactive"]
        ),
        "orphan_profiles_to_archive": sum(
            1 for entry in orphan_profiles if entry["changes"]
        ),
        "products_to_deactivate": sum(1 for merge in merges if merge["changes"]),
        "zero_option_products_to_deactivate": sum(
            1 for entry in zero_products if entry["changes"]
        ),
        "products_to_update": len(product_updates),
        "product_field_changes": sum(
            len(update["changes"]) for update in product_updates
        ),
        "job_product_repoints": len(job_repoints),
        "stock_presets_to_clone": len(clones),
        "warnings": len(warnings),
    }
    counts["total_changes"] = (
        counts["profiles_to_archive"]
        + counts["orphan_profiles_to_archive"]
        + sum(len(merge["changes"]) for merge in merges)
        + sum(len(entry["changes"]) for entry in zero_products)
        + counts["product_field_changes"]
        + counts["job_product_repoints"]
        + sum(len(clone["changes"]) for clone in clones)
    )
    return {
        "dry_run": True,
        "archive_profiles": archives,
        "product_merges": merges,
        "zero_option_products": zero_products,
        "orphan_profiles": orphan_profiles,
        "job_product_repoints": job_repoints,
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

    for entry in plan.get("orphan_profiles", []):
        fields = [c["field"] for c in entry["changes"]]
        if not fields:
            continue
        updated = CutterProfile.objects.filter(pk=entry["id"]).update(
            **{c["field"]: c["to"] for c in entry["changes"]}
        )
        applied["profiles_archived"] += updated
        applied["orphan_profiles_archived"] += updated

    for merge in plan["product_merges"]:
        if not merge["changes"]:
            continue
        updated = Product.objects.filter(pk=merge["deactivated_id"]).update(
            **{c["field"]: c["to"] for c in merge["changes"]}
        )
        applied["products_deactivated"] += updated

    for entry in plan.get("zero_option_products", []):
        fields = [c["field"] for c in entry["changes"]]
        if not fields:
            continue
        updated = Product.objects.filter(pk=entry["id"]).update(
            **{c["field"]: c["to"] for c in entry["changes"]}
        )
        applied["products_deactivated"] += updated
        applied["zero_option_products_deactivated"] += updated

    for entry in plan.get("job_product_repoints", []):
        job_model = PrintJob if entry["model"] == "PrintJob" else MailMergeJob
        updated = job_model.objects.filter(
            pk=entry["job_id"], product_id=entry["from_product_id"]
        ).update(product_id=entry["to_product_id"])
        if entry["model"] == "PrintJob":
            applied["print_jobs_repointed"] += updated
        else:
            applied["mailmerge_jobs_repointed"] += updated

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
