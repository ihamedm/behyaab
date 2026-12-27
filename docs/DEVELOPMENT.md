# Behyaab · Development rules

Standing rules for every agent working on this project. Read once at session
start; do not wait for the owner to repeat them. Changes to these rules need
the owner's approval (and follow the ADR process for stack-level decisions).

## Source of truth for task state

1. `tasks/ROADMAP.md` — phases and tasks with "Done when"; tick only here.
2. `tasks/BOARD.md` — the kanban (Doing / Ready / Review / Blocked / Done).
3. `tasks/WORKLOG.md` — append-only session history.
4. `tasks/BACKLOG.md` — unplanned ideas.

## The roadmap page (`/roadmap`)

The API serves a read-only, Persian, board-style page at `GET /roadmap`:
the kanban board, the roadmap phases and the backlog. All visible labels and
task titles are Persian. It is **generated live** from `tasks/BOARD.md`,
`tasks/ROADMAP.md` and `tasks/BACKLOG.md` — there is nothing to update by
hand. Therefore:

- Every task-state change (start, finish, block, move) **must** be committed to
  `tasks/BOARD.md` (and ticked in `tasks/ROADMAP.md` when done) in the same
  commit as the work itself. New ideas go to `tasks/BACKLOG.md`.
- When a task adds or renames task titles, update the Persian titles in
  `src/behyaab/roadmap.py` (`TASKS_FA`, `BACKLOG_ITEMS_FA`, `PHASE_NAMES_FA`)
  in the same commit; unknown titles fall back to the original English text.
- See `tasks/README.md` for the short checklist every agent follows.
- If the page renders wrong after a board/roadmap edit, fix the page or the
  file format — never leave the board in a shape the page cannot parse.
- The page is read-only for users; do not add write endpoints to it.

## Visual verification and local stack

- The agent has full access to the owner's Chrome through the OpenCode browser
  plugin. Every task with a visible result (pages, widgets, UI, docs previews)
  must be visually tested in the browser before it is marked done, and the
  owner should be able to see the result in their browser.
- The agent is authorized to run Docker and `docker compose` on the owner's
  machine to build, start, stop and inspect the stack for development and
  verification. Do not ask the owner to run it just to see the result; the
  agent runs it and shares the URL/tab.

## Working rules (summary; AGENTS.md has the full protocol)

- Conventional Commits with `[P*.task]` tag; push after every working step.
- No release process: do not add release tasks, release tags or GitHub releases; docs version notes are optional and not gated on publication.
- `main` stays green: CI (lint, tests, build, gitleaks) must pass.
- CPU only. Never commit secrets or real customer data.
- Prices/stock/shelf codes come from the database, never from a model.
- New ideas → `tasks/BACKLOG.md`. Stack changes → ADR + owner approval.
- UI text on the roadmap page is Persian; code, commits and technical docs
  (including this file) are English.
