from celery import shared_task


@shared_task
def sync_fiery_paper_catalog_task(dry_run: bool = False) -> dict:
    """Read-only sync of Fiery paper catalog identity fields onto PaperStock."""
    from .paper_catalog import sync_paper_catalog

    result = sync_paper_catalog(dry_run=dry_run)
    return {
        "dry_run": result["dry_run"],
        "updated": result["updated"],
        "refreshed": result.get("refreshed", []),
        "deactivated": result.get("deactivated", []),
        "needs_manual_mapping": result.get("needs_manual_mapping", []),
        "summary": result["report"]["summary"],
        "coverage": result["report"].get("coverage", {}),
    }
