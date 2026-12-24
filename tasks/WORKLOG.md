# Behyaab · Work log

Append only. Newest entry at the bottom. Format is defined in AGENTS.md.

## 2026-12-24 · QwenWork · P0.1
Did: moved task files (ROADMAP/BOARD/WORKLOG/BACKLOG) to tasks/; updated AGENTS.md and PROPOSAL.md paths; added Apache-2.0 LICENSE, bilingual README, docs/adr/.
Not finished: P0.1 done-when requires the repo to be public (owner action).
Next step: P0.2 FastAPI skeleton.
Problems: none.
Commits: this entry.

## 2026-12-24 · QwenWork · P0.2
Did: FastAPI skeleton under src/behyaab (app factory, env config via BEHYAAB_*, JSON stdout logging, /health); tests in tests/test_health.py.
Not finished: nothing.
Next step: P0.3 Docker Compose (api, worker, postgres).
Problems: uvicorn/starlette deprecation warning about httpx vs httpx2 in TestClient; harmless.
Commits: chore(board): start P0.2; feat(api): FastAPI skeleton [P0.2].
