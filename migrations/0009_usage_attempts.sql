-- 0009: persist fallback provider attempts for accurate fallback-rate metrics (P7.3).
ALTER TABLE llm_usage
    ADD COLUMN attempts text[] NOT NULL DEFAULT '{}';
