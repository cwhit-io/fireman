-- =============================================================================
-- Ember / Fireman — Step 3 Draft: PostgreSQL SKIP LOCKED Job Queue
-- =============================================================================
-- STATUS: DRAFT ONLY (Milestone 1).
-- Do NOT apply this schema yet and do NOT disable Celery/Beat/Redis in this PR.
-- Intended for Step 3 of docs/RUST_MIGRATION_PLAN.md on PostgreSQL 18+.
--
-- Contract rules:
--   * Payloads and results are plain UTF-8 JSONB (never Python pickle).
--   * File references inside payload MUST be relative paths under MEDIA_ROOT.
--   * Core print tables (jobs_printjob, mailmerge_mailmergejob, etc.) remain
--     authoritative for domain state; this queue coordinates execution only.
-- =============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS ember_job_queue (
    id              BIGSERIAL PRIMARY KEY,
    queue           TEXT        NOT NULL DEFAULT 'default',
    task_name       TEXT        NOT NULL,
    status          TEXT        NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'dead')),
    priority        SMALLINT    NOT NULL DEFAULT 100,
    payload         JSONB       NOT NULL DEFAULT '{}'::jsonb,
    result          JSONB,
    idempotency_key TEXT,

    attempts        INTEGER     NOT NULL DEFAULT 0,
    max_attempts    INTEGER     NOT NULL DEFAULT 3,
    run_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at       TIMESTAMPTZ,
    locked_by       TEXT,
    lock_expires_at TIMESTAMPTZ,
    last_error      TEXT        NOT NULL DEFAULT '',

    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at    TIMESTAMPTZ
);

-- Fast claim index for workers polling ready jobs in priority + FIFO order.
CREATE INDEX IF NOT EXISTS idx_ember_job_queue_claim
    ON ember_job_queue (queue, priority ASC, run_at ASC, id ASC)
    WHERE status = 'pending';

-- Fast stale-lock reaper index for workers that crashed mid-job.
CREATE INDEX IF NOT EXISTS idx_ember_job_queue_stale_locks
    ON ember_job_queue (lock_expires_at)
    WHERE status = 'running';

-- Optional deduplication for idempotent tasks (e.g., reconcile_printer_status).
CREATE UNIQUE INDEX IF NOT EXISTS idx_ember_job_queue_idempotency_active
    ON ember_job_queue (task_name, idempotency_key)
    WHERE idempotency_key IS NOT NULL AND status IN ('pending', 'running');

-- Periodic schedule registry to replace Celery Beat (CELERY_BEAT_SCHEDULE):
--   * apps.jobs.tasks.purge_old_jobs_task         (daily 03:15 UTC)
--   * apps.routing.tasks.reconcile_printer_status (every 120s)
--   * core.tasks.cleanup_qr_logos_task            (daily 03:30 UTC)
CREATE TABLE IF NOT EXISTS ember_periodic_schedules (
    name            TEXT        PRIMARY KEY,
    queue           TEXT        NOT NULL DEFAULT 'default',
    task_name       TEXT        NOT NULL,
    payload         JSONB       NOT NULL DEFAULT '{}'::jsonb,
    cron_expr       TEXT,
    interval_secs   INTEGER,
    enabled         BOOLEAN     NOT NULL DEFAULT TRUE,
    last_enqueued_at TIMESTAMPTZ,
    next_run_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_schedule_cadence
        CHECK (cron_expr IS NOT NULL OR interval_secs IS NOT NULL)
);

COMMIT;

-- =============================================================================
-- Reference Worker Queries (Step 3 Rust Worker Loop)
-- =============================================================================
--
-- 1. Claim the next ready job atomically (SKIP LOCKED prevents contention):
--
--    WITH next_job AS (
--        SELECT id
--        FROM ember_job_queue
--        WHERE queue = $1
--          AND status = 'pending'
--          AND run_at <= now()
--        ORDER BY priority ASC, run_at ASC, id ASC
--        FOR UPDATE SKIP LOCKED
--        LIMIT 1
--    )
--    UPDATE ember_job_queue q
--    SET status          = 'running',
--        attempts        = q.attempts + 1,
--        locked_at       = now(),
--        locked_by       = $2,                       -- e.g. hostname:pid:worker_idx
--        lock_expires_at = now() + ($3 * interval '1 second'),
--        updated_at      = now()
--    FROM next_job
--    WHERE q.id = next_job.id
--    RETURNING q.id, q.task_name, q.payload, q.attempts, q.max_attempts;
--
-- 2. Extend lock heartbeat while running a long impose / mailmerge job:
--
--    UPDATE ember_job_queue
--    SET lock_expires_at = now() + ($2 * interval '1 second'),
--        updated_at      = now()
--    WHERE id = $1 AND status = 'running' AND locked_by = $3;
--
-- 3. Mark succeeded:
--
--    UPDATE ember_job_queue
--    SET status          = 'succeeded',
--        result          = $2::jsonb,
--        locked_at       = NULL,
--        locked_by       = NULL,
--        lock_expires_at = NULL,
--        completed_at    = now(),
--        updated_at      = now()
--    WHERE id = $1 AND locked_by = $3;
--
-- 4. Retry with exponential backoff or move to dead-letter:
--
--    UPDATE ember_job_queue
--    SET status          = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'pending' END,
--        run_at          = CASE
--                              WHEN attempts >= max_attempts THEN run_at
--                              ELSE now() + (power(2, LEAST(attempts, 8)) * interval '5 seconds')
--                          END,
--        last_error      = $2,
--        locked_at       = NULL,
--        locked_by       = NULL,
--        lock_expires_at = NULL,
--        updated_at      = now()
--    WHERE id = $1 AND locked_by = $3;
--
-- 5. Reap expired locks from crashed workers (run periodically):
--
--    UPDATE ember_job_queue
--    SET status          = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'pending' END,
--        last_error      = CASE
--                              WHEN last_error = '' THEN 'worker lock expired'
--                              ELSE last_error || E'\nworker lock expired'
--                          END,
--        locked_at       = NULL,
--        locked_by       = NULL,
--        lock_expires_at = NULL,
--        updated_at      = now()
--    WHERE status = 'running'
--      AND lock_expires_at < now();
--
-- 6. Low-latency wakeup (optional trigger on INSERT):
--    NOTIFY ember_job_queue, '<queue>';
