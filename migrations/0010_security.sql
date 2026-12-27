-- 0010: workspace allowed embedding domains (P8.4).
-- Empty array keeps the historical wildcard widget CSP; non-empty restricts
-- the widget page frame-ancestors to 'self' plus these sources.
ALTER TABLE workspaces
    ADD COLUMN allowed_domains text[] NOT NULL DEFAULT '{}';
