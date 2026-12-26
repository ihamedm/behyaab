-- 0003: conversation memory for cited answers (P5.5).
-- Messages carry a restricted flag so public API keys never receive history
-- that was produced under a restricted-scope key.

CREATE TABLE conversations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    collection_id uuid NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX conversations_workspace_idx ON conversations (workspace_id);
CREATE INDEX conversations_collection_idx ON conversations (collection_id);

CREATE TABLE conversation_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL,
    rewritten_query text,
    restricted boolean NOT NULL DEFAULT false,
    citations jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX conversation_messages_conversation_idx
    ON conversation_messages (conversation_id, created_at, id);
