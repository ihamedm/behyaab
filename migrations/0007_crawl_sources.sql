-- 0007: website crawler sources and scheduling (P6.6).
-- Crawler sources reuse the sources table (kind = 'crawler'); config holds
-- {"start_url": "..."}. The worker enqueues crawl_source jobs when due.

ALTER TABLE sources
    ADD COLUMN schedule_minutes integer NOT NULL DEFAULT 60
        CHECK (schedule_minutes BETWEEN 1 AND 10080),
    ADD COLUMN enabled boolean NOT NULL DEFAULT true,
    ADD COLUMN next_run_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN last_run_at timestamptz,
    ADD COLUMN last_status text CHECK (last_status IN ('ok', 'failed')),
    ADD COLUMN last_error text,
    ADD COLUMN last_pages integer;

CREATE INDEX sources_crawler_due_idx
    ON sources (next_run_at)
    WHERE kind = 'crawler' AND enabled;
