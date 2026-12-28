-- 0013: workflow editor permissions and drafts (P9.5).

ALTER TABLE workflows
    ADD COLUMN draft_json jsonb;

UPDATE roles
SET permissions = array_append(permissions, 'manage_workflows')
WHERE name IN ('owner', 'admin')
  AND NOT ('manage_workflows' = ANY(permissions));

UPDATE roles
SET permissions = array_append(permissions, 'view_workflows')
WHERE name IN ('owner', 'admin', 'viewer')
  AND NOT ('view_workflows' = ANY(permissions));
