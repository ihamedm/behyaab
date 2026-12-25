# Behyaab · Task files

These files are the single source of truth for task state. The API renders
them live as a read-only Persian roadmap page at `GET /roadmap`.

| File | What it holds |
|---|---|
| `ROADMAP.md` | Phases and tasks with "Done when". Tick a box only when the task is done. |
| `BOARD.md` | Kanban columns: Doing / Ready / Review / Blocked / Done. |
| `WORKLOG.md` | Append-only session history and handoff notes. |
| `BACKLOG.md` | Unplanned ideas, grouped by category. |

## Mandatory rule for every agent

Whenever you start, move, block, review or finish a task, update these files
**in the same commit as the work**:

- starting: move the card to Doing and commit `chore(board): start P1.2`;
- finishing: tick the task in `ROADMAP.md` and move the card to Done in `BOARD.md`;
- new idea: add it to `BACKLOG.md`;
- end of session: append an entry to `WORKLOG.md`.

Do not edit the roadmap page directly; it is generated from these files.
Keep their headings and `- [ ]` / `- [x]` list format intact so the page
keeps parsing. Full protocol: `AGENTS.md`. Project rules: `docs/DEVELOPMENT.md`.
