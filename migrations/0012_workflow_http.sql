-- 0012: workflow HTTP allowlist and encrypted workspace HTTP secrets (P9.4).
ALTER TABLE workspaces
    ADD COLUMN http_allowlist text[] NOT NULL DEFAULT '{}';

CREATE TABLE workspace_http_secrets (
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    name text NOT NULL,
    value_encrypted text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, name)
);
