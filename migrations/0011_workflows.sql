-- 0011: workflow definitions, immutable versions and run records (P9.2, ADR 0005).

CREATE TABLE workflows (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    collection_id uuid NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    name text NOT NULL,
    description text NOT NULL DEFAULT '',
    enabled boolean NOT NULL DEFAULT true,
    current_version integer NOT NULL DEFAULT 1 CHECK (current_version > 0),
    definition_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, name)
);

CREATE INDEX workflows_workspace_idx ON workflows (workspace_id);
CREATE INDEX workflows_collection_idx ON workflows (collection_id);

CREATE TABLE workflow_versions (
    workflow_id uuid NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version > 0),
    definition_json jsonb NOT NULL,
    created_by uuid REFERENCES dashboard_users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workflow_id, version)
);

CREATE TABLE workflow_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    workflow_id uuid NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    workflow_version integer NOT NULL,
    trigger jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL CHECK (status IN ('ok', 'error')),
    elapsed_ms double precision NOT NULL DEFAULT 0,
    error_code text,
    error_message text,
    output_json jsonb,
    trace_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX workflow_runs_workflow_idx ON workflow_runs (workflow_id, created_at DESC);
CREATE INDEX workflow_runs_created_idx ON workflow_runs (created_at);
