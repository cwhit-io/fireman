"""Owner-approved PaperStock catalog curation (mappings + retirements).

Applies the owner's decisions for the PaperStock -> Fiery paper catalog
mapping:

* link the three Omnilux 60# sheets to the catalog 65#/86 gsm parent-sheet
  entries, and the 12x18 80# Blazer cover to the 100# satin entry
  (preferring the cleaner 1009 entry over near-duplicate 63174);
* link the remaining exact rows: 13x19 100# Blazer/Platinum satin covers to
  the shared 82442 entry (Blazer active, Platinum inactive), both A6
  envelopes to the shared 700 entry (24# Wove active, 70# Lynx inactive),
  `8.5x11-80-gloss` to 127440 (LetterR/SEF, active), and `env-10-60-lynx`
  to 75180 (active; `env-10-window` stays linked inactive);
* keep print preset fields (duplex/color/finishing/fiery options/preset)
  identical across rows that share a catalog pcmid so brand does not change
  print settings;
* append replacement notes while preserving local keys, prices, CMP fields,
  and print presets;
* retire the unused Boise/Eagle/Astrobrights rows and the unprintable
  `8.5x11-65-omnilux-cover` (delete unreferenced rows, archive rows still
  referenced by saved data).

Building a plan is read-only. Writes happen only through
:func:`apply_curation_plan` (or :func:`curate_paper_stocks` when
``dry_run=False``).
"""

from __future__ import annotations

from datetime import datetime

from django.apps import apps
from django.db import transaction
from django.utils import timezone

from .models import PaperStock, parse_catalog_dimension
from .paper_catalog import (
    CatalogEntry,
    apply_catalog_entry,
    catalog_entry_collisions,
    catalog_entry_fields,
    parse_catalog_entry,
)

OMNILUX_NOTE = (
    "Carried Fiery catalog stock is 65#/86gsm replacing 60#; "
    "price may need owner update."
)
BLAZER_COVER_NOTE = (
    "Carried Fiery catalog stock is 100# satin replacing 80#; "
    "price may need owner update."
)
COVER_100_BLAZER_NOTE = (
    "Mapped to Fiery catalog 13x19_270gsm_Cover_100#_Satin_13x19 "
    "(pcmid 82442, raw 257 gsm / 100# satin); Blazer and Platinum covers "
    "share print settings."
)
COVER_100_PLATINUM_NOTE = (
    "Mapped to Fiery catalog 13x19_270gsm_Cover_100#_Satin_13x19 "
    "(pcmid 82442, shared with Blazer cover); kept inactive because Blazer "
    "is the carried brand."
)
A6_24_NOTE = (
    "Mapped to Fiery catalog Envelope_A6 (pcmid 700, generic 99 gsm, shared "
    "with A6 70# Lynx); 24# Wove is the carried A6 stock."
)
A6_70_NOTE = (
    "Mapped to Fiery catalog Envelope_A6 (pcmid 700, generic 99 gsm, shared "
    "with A6 24# Wove); kept inactive because 24# Wove is carried."
)
ENV_10_LYNX_NOTE = (
    "Mapped to Fiery catalog Envelope_#10 (pcmid 75180, generic 99 gsm, "
    "shared with #10 window row); active carried #10 stock."
)
GLOSS_80_NOTE = (
    "Mapped to Fiery catalog 8.5x11S_118gsm_Text_080#_Gloss "
    "(pcmid 127440, LetterR/SEF)."
)
RETIRED_ARCHIVE_NOTE = (
    "Retired from the PaperStock catalog; kept inactive because saved data "
    "references it."
)

# Owner answers (dev-1, 2026-12-22). pcmid is the catalog entry to link;
# note is the replacement note appended to local notes; active is the
# carried stock flag.
APPROVED_CATALOG_MAPPINGS: dict[str, dict[str, str | bool]] = {
    "11x17-60-omnilux": {"pcmid": "73471", "note": OMNILUX_NOTE, "active": True},
    "13x19-60-omnilux": {"pcmid": "1017", "note": OMNILUX_NOTE, "active": True},
    "8.5x11-60-omnilux": {"pcmid": "127444", "note": OMNILUX_NOTE, "active": True},
    "12x18-80-blazer-cover": {
        "pcmid": "1009",
        "note": BLAZER_COVER_NOTE,
        "active": True,
    },
    "13x19-100-blazer-cover": {
        "pcmid": "82442",
        "note": COVER_100_BLAZER_NOTE,
        "active": True,
    },
    "13x19-100-platinum-silk-cover": {
        "pcmid": "82442",
        "note": COVER_100_PLATINUM_NOTE,
        "active": False,
    },
    "env-a6-24-wove": {"pcmid": "700", "note": A6_24_NOTE, "active": True},
    "env-a6-70-lynx": {"pcmid": "700", "note": A6_70_NOTE, "active": False},
    "env-10-60-lynx": {
        "pcmid": "75180",
        "note": ENV_10_LYNX_NOTE,
        "active": True,
    },
    "env-10-window": {"pcmid": "75180", "note": "", "active": False},
    "8.5x11-80-gloss": {
        "pcmid": "127440",
        "note": GLOSS_80_NOTE,
        "active": True,
    },
}

# Unused Boise copy + 9 Eagle Premium colors + 2 Astrobrights colors, plus
# the unprintable 8.5x11 65# Omnilux cover.
RETIRED_STOCK_KEYS: tuple[str, ...] = (
    "8.5x11-20-boise",
    "8.5x11-20-eagle-blue",
    "8.5x11-20-eagle-canary",
    "8.5x11-20-eagle-gold",
    "8.5x11-20-eagle-gray",
    "8.5x11-20-eagle-green",
    "8.5x11-20-eagle-ivory",
    "8.5x11-20-eagle-lavender",
    "8.5x11-20-eagle-pink",
    "8.5x11-20-eagle-salmon",
    "8.5x11-astro-martian-green",
    "8.5x11-astro-solar-yellow",
    "8.5x11-65-omnilux-cover",
)

# Print preset fields that must match across brand rows sharing one pcmid.
PRINT_PRESET_FIELDS: tuple[str, ...] = (
    "duplex",
    "color_mode",
    "finishing",
    "fiery_options",
    "extra_lpr_options",
    "fiery_preset_id",
    "printer_queue",
    "hold",
)


class PaperCurationError(RuntimeError):
    """The curation plan cannot be applied safely."""


def append_note(existing: str, addition: str) -> str:
    """Append *addition* to *existing* notes once (idempotent)."""
    existing = (existing or "").strip()
    addition = (addition or "").strip()
    if not addition or addition in existing:
        return existing
    if not existing:
        return addition
    return f"{existing} {addition}"


def _json_contains_key(value, stock_key: str) -> bool:
    if isinstance(value, str):
        return value == stock_key
    if isinstance(value, dict):
        return any(_json_contains_key(item, stock_key) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_json_contains_key(item, stock_key) for item in value)
    return False


def _json_references(stock: PaperStock) -> dict[str, int]:
    from apps.jobs.models import PrintJob
    from apps.tracking.models import PrintLog

    from .models import Estimate

    refs: dict[str, int] = {}
    sources = (
        ("Estimate.lines", Estimate, "lines"),
        ("PrintJob.job_spec", PrintJob, "job_spec"),
        ("PrintLog.raw_data", PrintLog, "raw_data"),
    )
    for label, model, field_name in sources:
        count = 0
        for value in model.objects.values_list(field_name, flat=True).iterator():
            if _json_contains_key(value, stock.key):
                count += 1
        if count:
            refs[label] = count
    return refs


def stock_references(stock: PaperStock) -> dict[str, int]:
    """All known references to *stock* from saved data.

    Checks every ForeignKey to PaperStock (including Estimate, PrintJob,
    MailMergeJob, PrintLog, and Product.default_paper_stock) plus saved JSON
    lines/specs that resolve a paper stock by key. Derived Product options are
    computed from active stocks, so inactive retired rows do not create stored
    option references.
    """
    refs: dict[str, int] = {}
    for model in apps.get_models():
        if model is PaperStock:
            continue
        for field in model._meta.get_fields():
            if not getattr(field, "is_relation", False):
                continue
            if not getattr(field, "many_to_one", False):
                continue
            related = getattr(field, "related_model", None)
            if related is None:
                continue
            if (
                related._meta.app_label != "estimates"
                or related._meta.model_name != "paperstock"
            ):
                continue
            count = model._default_manager.filter(**{field.name: stock}).count()
            if count:
                refs[f"{model._meta.label}.{field.name}"] = count
    refs.update(_json_references(stock))
    return refs


def _catalog_entries(*, catalog=None, entries=None, client=None) -> list[CatalogEntry]:
    if entries is not None:
        return list(entries)
    if catalog is not None:
        return [parse_catalog_entry(raw) for raw in catalog]
    from .paper_catalog import fetch_paper_catalog

    return [parse_catalog_entry(raw) for raw in fetch_paper_catalog(client=client)]


def _catalog_dimension_error(stock: PaperStock, entry: CatalogEntry) -> str | None:
    if entry.kind != stock.kind:
        return (
            f"catalog entry {entry.pcmid} is kind {entry.kind!r}, "
            f"stock is {stock.kind!r}"
        )
    if stock.kind != PaperStock.Kind.SHEET:
        return None
    if stock.sheet_width is None or stock.sheet_height is None:
        return None
    catalog_dims = parse_catalog_dimension(entry.dimension)
    if catalog_dims is None:
        return f"catalog entry {entry.pcmid} has no usable Dimension"
    current = sorted((float(stock.sheet_width), float(stock.sheet_height)))
    expected = sorted((float(catalog_dims[0]), float(catalog_dims[1])))
    if any(abs(a - b) > 1.0 for a, b in zip(current, expected, strict=True)):
        return (
            f"catalog entry {entry.pcmid} dimension {entry.dimension!r} does not "
            f"match local sheet dimensions {stock.sheet_width}x{stock.sheet_height}"
        )
    return None


def _mapping_is_current(
    stock: PaperStock, fields: dict, note_after: str, active: bool
) -> bool:
    if bool(stock.active) is not bool(active):
        return False
    if (stock.notes or "").strip() != note_after:
        return False
    for field, value in fields.items():
        if field == "fiery_synced_at":
            continue
        if getattr(stock, field) != value:
            return False
    return True


def _preset_sync_plan(
    stocks: list[PaperStock],
    pcmids: dict[str, str],
    active_flags: dict[str, bool],
) -> list[dict]:
    groups: dict[str, list[PaperStock]] = {}
    for stock in stocks:
        pcmid = pcmids.get(stock.key, "")
        if pcmid:
            groups.setdefault(pcmid, []).append(stock)
    records: list[dict] = []
    for pcmid in sorted(groups):
        group = groups[pcmid]
        if len(group) < 2:
            continue
        source = sorted(
            group,
            key=lambda item: (
                not active_flags.get(item.key, bool(item.active)),
                item.key,
            ),
        )[0]
        source_values = {field: getattr(source, field) for field in PRINT_PRESET_FIELDS}
        for target in sorted(
            (item for item in group if item.pk != source.pk),
            key=lambda item: item.key,
        ):
            changes = {}
            for field in PRINT_PRESET_FIELDS:
                current = getattr(target, field)
                desired = source_values[field]
                if current != desired:
                    changes[field] = {"from": current, "to": desired}
            if changes:
                records.append(
                    {
                        "pcmid": pcmid,
                        "source_key": source.key,
                        "target_key": target.key,
                        "target_pk": target.pk,
                        "changes": changes,
                    }
                )
    return records


def build_curation_plan(
    *,
    catalog: list[dict] | None = None,
    entries: list[CatalogEntry] | None = None,
    client=None,
    now: datetime | None = None,
) -> dict:
    """Read-only plan for the owner-approved mappings and retirements."""
    parsed = _catalog_entries(catalog=catalog, entries=entries, client=client)
    entries_by_key: dict[str, CatalogEntry] = {}
    for entry in parsed:
        for key in (entry.pcmid, entry.id):
            if key:
                entries_by_key[str(key)] = entry
    now = now or timezone.now()
    errors: list[str] = []
    mappings: list[dict] = []
    plan_entries: dict[str, CatalogEntry] = {}

    for stock_key, spec in APPROVED_CATALOG_MAPPINGS.items():
        stock = PaperStock.objects.filter(key=stock_key).first()
        if stock is None:
            errors.append(f"PaperStock {stock_key!r} does not exist.")
            continue
        pcmid = str(spec["pcmid"])
        entry = entries_by_key.get(pcmid)
        if entry is None:
            errors.append(
                f"Fiery catalog entry pcmid {pcmid} not found for {stock_key!r}."
            )
            continue
        dimension_error = _catalog_dimension_error(stock, entry)
        if dimension_error:
            errors.append(f"{stock_key!r}: {dimension_error}.")
            continue
        fields = catalog_entry_fields(entry, now=now)
        note_after = append_note(stock.notes, str(spec["note"]))
        active_after = bool(spec["active"])
        changed = not _mapping_is_current(stock, fields, note_after, active_after)
        collisions = [
            other.key for other in catalog_entry_collisions(pcmid, exclude_pk=stock.pk)
        ]
        mappings.append(
            {
                "stock_key": stock_key,
                "stock_pk": stock.pk,
                "name": stock.name,
                "pcmid": pcmid,
                "catalog_id": entry.id,
                "catalog_name": entry.name,
                "media_type": entry.media_type,
                "media_weight": entry.media_weight,
                "weight_gsm": (
                    str(entry.weight_gsm) if entry.weight_gsm is not None else ""
                ),
                "media_color": entry.media_color,
                "print_size": entry.print_size,
                "dimension": entry.dimension,
                "sheet_width": str(fields["sheet_width"]),
                "sheet_height": str(fields["sheet_height"]),
                "active_before": bool(stock.active),
                "active_after": active_after,
                "pcmid_before": stock.fiery_pcmid or "",
                "note_before": stock.notes or "",
                "note_after": note_after,
                "changed": changed,
                "collisions": collisions,
            }
        )
        plan_entries[stock_key] = entry

    stocks = list(PaperStock.objects.order_by("key"))
    plan_pcmids = {stock.key: (stock.fiery_pcmid or "") for stock in stocks}
    plan_active = {stock.key: bool(stock.active) for stock in stocks}
    for record in mappings:
        plan_pcmids[record["stock_key"]] = record["pcmid"]
        plan_active[record["stock_key"]] = record["active_after"]
    preset_sync = _preset_sync_plan(stocks, plan_pcmids, plan_active)

    retirements: list[dict] = []
    for stock_key in RETIRED_STOCK_KEYS:
        stock = PaperStock.objects.filter(key=stock_key).first()
        if stock is None:
            retirements.append(
                {
                    "key": stock_key,
                    "pk": None,
                    "name": "",
                    "action": "absent",
                    "references": {},
                }
            )
            continue
        refs = stock_references(stock)
        retirements.append(
            {
                "key": stock_key,
                "pk": stock.pk,
                "name": stock.name,
                "action": "archive" if refs else "delete",
                "references": refs,
            }
        )

    summary = {
        "mappings": len(mappings),
        "mapping_changes": sum(1 for item in mappings if item["changed"]),
        "preset_syncs": len(preset_sync),
        "retired_delete": sum(1 for item in retirements if item["action"] == "delete"),
        "retired_archive": sum(
            1 for item in retirements if item["action"] == "archive"
        ),
        "retired_absent": sum(1 for item in retirements if item["action"] == "absent"),
        "errors": len(errors),
    }
    return {
        "generated_at": now.isoformat(),
        "summary": summary,
        "mappings": mappings,
        "preset_sync": preset_sync,
        "retirements": retirements,
        "errors": errors,
        "_entries": plan_entries,
    }


def _apply_shared_preset_sync() -> list[dict]:
    stocks = list(PaperStock.objects.order_by("key"))
    pcmids = {stock.key: (stock.fiery_pcmid or "") for stock in stocks}
    active_flags = {stock.key: bool(stock.active) for stock in stocks}
    records = _preset_sync_plan(stocks, pcmids, active_flags)
    applied: list[dict] = []
    for record in records:
        source = PaperStock.objects.filter(key=record["source_key"]).first()
        target = PaperStock.objects.filter(key=record["target_key"]).first()
        if source is None or target is None:
            continue
        update_fields = []
        for field in record["changes"]:
            setattr(target, field, getattr(source, field))
            update_fields.append(field)
        update_fields.append("updated_at")
        target.save(update_fields=update_fields)
        applied.append(
            {
                "pcmid": record["pcmid"],
                "source_key": record["source_key"],
                "target_key": record["target_key"],
                "fields": sorted(record["changes"]),
            }
        )
    return applied


def apply_curation_plan(plan: dict, *, now: datetime | None = None) -> dict:
    """Write a plan built by :func:`build_curation_plan`."""
    if plan.get("errors"):
        raise PaperCurationError("; ".join(plan["errors"]))
    now = now or timezone.now()
    plan_entries: dict[str, CatalogEntry] = plan.get("_entries", {})
    updated: list[str] = []
    deleted: list[str] = []
    archived: list[str] = []

    with transaction.atomic():
        for record in plan.get("mappings", []):
            stock_key = record["stock_key"]
            stock = PaperStock.objects.filter(pk=record["stock_pk"]).first()
            entry = plan_entries.get(stock_key)
            if stock is None or entry is None:
                continue
            spec = APPROVED_CATALOG_MAPPINGS[stock_key]
            fields = catalog_entry_fields(entry, now=now)
            note_after = append_note(stock.notes, str(spec["note"]))
            active_after = bool(spec["active"])
            if _mapping_is_current(stock, fields, note_after, active_after):
                continue
            apply_catalog_entry(stock, entry, activate=False, save=False, now=now)
            stock.active = active_after
            stock.notes = note_after
            stock.save()
            updated.append(stock_key)

        preset_synced = _apply_shared_preset_sync()

        for record in plan.get("retirements", []):
            stock = PaperStock.objects.filter(key=record["key"]).first()
            if stock is None:
                continue
            refs = stock_references(stock)
            if refs:
                stock.active = False
                stock.needs_manual_mapping = False
                stock.notes = append_note(stock.notes, RETIRED_ARCHIVE_NOTE)
                stock.save(
                    update_fields=[
                        "active",
                        "needs_manual_mapping",
                        "notes",
                        "updated_at",
                    ]
                )
                archived.append(stock.key)
            else:
                key = stock.key
                stock.delete()
                deleted.append(key)

    return {
        "updated": updated,
        "deleted": deleted,
        "archived": archived,
        "preset_synced": preset_synced,
    }


def curate_paper_stocks(
    *,
    catalog: list[dict] | None = None,
    entries: list[CatalogEntry] | None = None,
    client=None,
    dry_run: bool = True,
    now: datetime | None = None,
) -> dict:
    """Build and (unless *dry_run*) apply the owner-approved curation."""
    plan = build_curation_plan(catalog=catalog, entries=entries, client=client, now=now)
    result = {
        "dry_run": bool(dry_run),
        "generated_at": plan["generated_at"],
        "summary": plan["summary"],
        "mappings": plan["mappings"],
        "preset_sync": plan["preset_sync"],
        "retirements": plan["retirements"],
        "errors": plan["errors"],
        "updated": [],
        "deleted": [],
        "archived": [],
        "preset_synced": [],
    }
    if dry_run:
        return result
    if plan["errors"]:
        raise PaperCurationError("; ".join(plan["errors"]))
    applied = apply_curation_plan(plan, now=now)
    result.update(applied)
    return result
