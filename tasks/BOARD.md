# Behyaab · Board

## Doing (max 1)
<!-- card: - [P1.1] title · agent · started · branch · Next step: ... -->
- [P1.1] Persian normalizer · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · Next step: implement normalize_persian and table-driven tests (ی/ک, ZWNJ, digits, diacritics)

## Ready

## Review (waiting for owner)
- [P0.1] Repository and agent files · QwenWork · 2026-12-24 · main · LICENSE + README (en/fa) + task files moved to tasks/ · pushed. Next step: owner confirms the repo is public.

## Blocked
- Owner: sample of the shop's Excel columns (fake values), needed for P3.1

## Done
- [P0.6] Persian roadmap page · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · GET /roadmap renders board, phases and backlog live in Persian (tests/test_roadmap.py: 7 passed); verified visually in Chrome via Docker; added tasks/README.md and docs/DEVELOPMENT.md rules; root md files moved to docs/.
- [P0.5] ADRs · QwenWork · 2026-12-25 · main · docs/adr/0001 stack, 0002 Postgres-backed queue (owner approved), 0003 reference machines (Mac M4 primary, Intel MacBook 2015 low-end baseline).
- [P0.4] CI · QwenWork · 2026-12-25 · main · GitHub Actions: lint (ruff), tests (pytest), docker build, gitleaks secret scanning on every push/PR.
- [P0.3] Docker Compose · QwenWork · 2026-12-25 · main · compose.yaml (api/worker/postgres, healthchecks, restart), Dockerfile, .dockerignore, pgvector image built from source, placeholder worker.
- [P0.2] Backend skeleton · QwenWork · 2026-12-24 · main · FastAPI app factory, env config (BEHYAAB_*), JSON logging, /health, pytest (3 passed).
