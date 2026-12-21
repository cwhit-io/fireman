# CUPS retirement checklist

Keep `FIERY_TRANSPORT=cups` as the default and retain the rollback image and queue until Christian signs off.

## Implemented

- #67–#69 optimized the PDF pipeline, introduced the Rust engine, corrected rotation and DPI handling, and improved preview delivery.
- #70 added the optional REST v5 Hold transport. #71 added shared caching and core/Rust improvements. #72 corrected print geometry, Hold handling and web routing.
- Wave 2 reuses Fiery sessions, tracks exact job IDs, adds held-job controls and cached discovery, queues log sync and lazy thumbnails, and reuses preflight metadata.

## Christian’s controlled FreeForm check

1. Record the current CUPS baseline and confirm FreeForm slot `formC1` is unused. Stop if occupied. Use a unique test name, asymmetric artwork and two synthetic addresses. Check the imposed preview, stock, duplex and orientation.
2. In an approved test deployment set `FIERY_TRANSPORT=api` for web and workers, apply migrations and reload both under change control. Verify discovery reports running. Keep Command WorkStation open on Hold and watch the active queue.
3. Send the gang-up artwork once. Match the exact returned ID to `<name>_master` in Hold. Verify Job Properties shows Create Master (`EFCreateMaster=formC1`) and no automatic print. Use Process and Hold only if required to generate the master. Verify the slot and preview before proceeding.
4. Send addresses once. Match the second ID to `<name>_addresses` in Hold and confirm Use Master (`EFUseMaster=formC1`). Process and Hold, then preview both records against the artwork. Check alignment, order, orientation, stock, sides and copies. Never release these tests to print.
5. Record IDs and results, remove only the test jobs and test master after verification. Stop on any unexpected release, duplicate, wrong slot or mismatch.

## Soak and rollback

- With approval, flip web and worker environments to `FIERY_TRANSPORT=api` and reload together. Track send count, failures, p95 acceptance latency, repeat 401s, unmatched IDs, duplicate jobs, unintended releases and log import gaps against the CUPS baseline across normal and FreeForm work.
- On failure pause submissions, inspect Hold by ID before any retry, restore `FIERY_TRANSPORT=cups`, reload both processes and verify queue health. Keep exact-ID tracking for previously accepted API jobs.
- After Christian approves the soak with zero unintended releases, duplicates or unresolved discrepancies, drain legacy SENT jobs and check for external queue consumers. In a separate change remove `docker/cups/`, its Compose wiring, Dockerfile packages `cups-client`, `cups-bsd` and `cups-ipp-utils`, CUPS send/health branches in `apps/routing/services.py`, the legacy IPP branch in `apps/routing/reconcile.py` and `apps/routing/ipp.py`. Update configuration, tests and deployment docs together.
