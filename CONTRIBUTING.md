# Contributing to Behyaab

Thanks for your interest! Behyaab is an open-source, Apache-2.0 Persian
semantic search and RAG core. Issues and pull requests are welcome.

## Ground rules

- **Never commit secrets or real customer data.** Use synthetic sample data
  (the repository already has generators under `benchmarks/` and
  `src/behyaab/catalogue.py`). Do not paste real business data into issues or
  PRs.
- **Code, comments, commits and technical docs are in English.** User guides
  and the README are bilingual (English + Persian).
- **CPU only.** Models and pipelines must run on CPU without GPU assumptions.
- **Prices, stock and shelf codes come from the database.** A language model
  must never generate or calculate them; restricted fields (e.g. purchase
  price) are filtered on the server before reaching a model or public client.
- **Stack changes need an ADR** in `docs/adr/` and owner approval.
- **Never force-push or rewrite published history.**

## Development workflow

The repository uses a kanban protocol described in `AGENTS.md` and
`docs/DEVELOPMENT.md`:

1. Read `tasks/BOARD.md` and the latest `tasks/WORKLOG.md` entries.
2. Move the task card to Doing with agent name, time and first step; commit
   `chore(board): start Px.y` and push.
3. Implement the smallest complete change with tests and docs. Commit early
   and often (`feat(scope): summary [Px.y]`).
4. Run `ruff check .`, `ruff format --check .` and the test suite against a
   disposable pgvector database.
5. Tick the task in `tasks/ROADMAP.md`, move the card to Done on
   `tasks/BOARD.md`, append a `tasks/WORKLOG.md` entry, and commit/push all of
   it together with the work.
6. If a task needs heavier hardware than available, move it to Blocked with the
   exact rerun command rather than leaving work half-tested.

## Local setup

Requirements: Python 3.12 (or `uv`), Docker with Compose and a PostgreSQL 16 +
pgvector image.

```bash
# Stack
docker compose up -d --build
curl http://localhost:8000/health

# Python dev dependencies (outside Docker or inside an API container)
uv sync --dev            # or: pip install -e . pytest httpx ruff
ruff check .
ruff format --check .

# Tests against a disposable pgvector database
docker exec behyaab-postgres-1 psql -U behyaab -d postgres -c "CREATE DATABASE behyaab_test"  # once
export BEHYAAB_TEST_DATABASE_URL=postgresql://behyaab:behyaab@localhost:5432/behyaab_test
pytest -q
```

CI runs `ruff`, `pytest` with a pgvector service, a Docker build, gitleaks
secret scanning and smoke benchmarks (see `.github/workflows/ci.yml`). Tests
that need the database skip when `BEHYAAB_TEST_DATABASE_URL` is not set, but
PRs must pass the full suite in CI.

Useful checks:

```bash
# Retrieval smoke report (no model download)
PYTHONPATH=src python benchmarks/retrieval_report.py --smoke \
  --database-url "$BEHYAAB_TEST_DATABASE_URL"
# Answer faithfulness/refusal smoke evaluation
PYTHONPATH=src python benchmarks/evaluate_answers.py --smoke
```

## Code conventions

- Python 3.12, type hints, `from __future__ import annotations`, ruff lint and
  format (default configuration).
- FastAPI routers live in `src/behyaab/<feature>.py` and are included in
  `src/behyaab/main.py`; database access uses `psycopg` and a connection from
  `get_db`.
- Migrations are additive SQL files in `migrations/`, applied in filename
  order by `python -m behyaab.db migrate`. Never edit an applied migration;
  add a new numbered one with a descriptive name and a short comment.
- Workspace isolation: every query must scope by the API key/session
  workspace; foreign resources return `404`.
- Field flags (`searchable`, `filterable`, `returned`, `restricted`) govern
  indexing, filtering and output; restricted values are removed server-side
  before any model call or response.
- HTML user/data text must be escaped (server templates) or inserted with
  `textContent` (widget/JS). Never build HTML from untrusted data.
- Structured Persian/English UI strings live in the relevant module/i18n
  helpers; pages should keep RTL Persian as default and support `?lang=en`.
- New retrieval changes must report before/after benchmark metrics (Phase 4
  scripts in `benchmarks/`), with an offline `--smoke` mode for CI.

## Testing expectations

- Add or update tests for every behavior change; database tests use the
  `requires_db` skip pattern and clean up their workspaces.
- Security-sensitive changes (auth, scopes, restricted fields, SSRF, XSS,
  rate limits) need explicit tests proving the negative case (401/403/404/422,
  restricted field absent, etc.).
- Prefer deterministic fakes/fake HTTP servers over live model downloads in
  tests. Never call external LLM providers from the test suite.
- Run `ruff check .`, `ruff format --check .` and `pytest -q` before opening a
  PR; paste the test count in the PR description.

## Commit and PR style

Use Conventional Commits with the task tag:

```text
feat(search): add weighted RRF fusion [P4.5]
fix(widget): convert Persian digits without String.translate [P6.5]
docs(guide): add English and Persian user guides [P8.5]
```

In a PR, describe:

- the problem and the approach,
- user-visible changes and docs updated,
- tests run and results (for retrieval changes include before/after metrics),
- any migration, configuration or security impact.

Keep PRs focused; unrelated refactors belong in separate changes. Update
`tasks/BACKLOG.md` for new ideas instead of silently expanding scope.

## Reporting bugs and requesting features

Open a GitHub issue with reproduction steps, expected vs actual behavior,
environment details (Docker/Compose, Python version, CPU-only), and synthetic
sample data. Do not include API keys, `.env` contents, real customer data or
backups. Security issues should avoid public proof-of-concept data dumps;
describe the impact and reproduction clearly.

## License

By contributing you agree that your contributions are licensed under
Apache-2.0 (see `LICENSE`). Benchmark data is CC BY 4.0.
