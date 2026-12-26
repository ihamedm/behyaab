-- 0006: workspace-scoped generation providers and encrypted API keys (P6.3).

CREATE TABLE workspace_providers (
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('cloud', 'local')),
    enabled boolean NOT NULL DEFAULT false,
    base_url text NOT NULL DEFAULT '',
    model text NOT NULL DEFAULT '',
    api_key_encrypted text NOT NULL DEFAULT '',
    timeout_seconds double precision NOT NULL CHECK (timeout_seconds > 0),
    priority integer NOT NULL CHECK (priority > 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, kind)
);
