-- 0008: analytics event retention per workspace (P7.1).
ALTER TABLE workspaces
    ADD COLUMN event_retention_days integer NOT NULL DEFAULT 90
    CHECK (event_retention_days BETWEEN 1 AND 3650);

CREATE INDEX events_workspace_type_created_idx
    ON events (workspace_id, event_type, created_at);
