# Behyaab · Agent instructions

Project **Behyaab** (بهیاب, behyaab.ir; repository and package name `behyaab`): open-source, self-hosted Persian semantic search and RAG core. Slogan: "Semantic search over your website data, always up to date."
Read `docs/ARCHITECTURE.md` once, then follow the protocol below. You may be continuing another agent's unfinished work, and you may be cut off at any moment.

## Files
| File | Role |
|---|---|
| `tasks/ROADMAP.md` | What each task is and its "Done when". Tick boxes only here and only when done. |
| `tasks/BOARD.md` | Kanban: the current state. |
| `tasks/WORKLOG.md` | Append-only history and handoff notes. |
| `tasks/BACKLOG.md` | Ideas not yet planned. |
| `tasks/README.md` | Quick reminder of the task-file update rules for agents. |
| `docs/DEVELOPMENT.md` | Standing development rules (approved by owner). |
| `docs/adr/` | Architecture decisions. |

## Start of session
1. `git pull --rebase`. Run `git status`; never discard work you did not create.
2. Read `tasks/BOARD.md` and the last 3 entries of `tasks/WORKLOG.md`.
3. If a card is in Doing, continue it from "Next step". Otherwise take the top card of `tasks/BOARD.md` Ready.
4. Move the card to Doing with agent name, time and first step. Commit `chore(board): start P1.2` and push.

## While working
- Only one card in Doing. If it needs more than one session, split it into subtasks on the card.
- After every working step: add tests, run lint and tests, update "Next step" on the card, commit, push.
- Never leave more than about 30 minutes of work uncommitted.
- `main` must stay green. If you must save broken work, push it to `wip/<task-id>` and write the branch name on the card.
- Commit format (Conventional Commits): `feat(search): add RRF fusion [P2.3]`.

## Roadmap page (`GET /roadmap`)
The API serves a read-only, Persian, board-style roadmap page generated live
from `tasks/BOARD.md`, `tasks/ROADMAP.md` and `tasks/BACKLOG.md` (see
`docs/DEVELOPMENT.md`). It has no separate data to update: every task-state
change **must** be written to those task files in the same commit as the work.
Never edit the page output directly.

## Finishing a card
1. Check every "Done when" item and record the evidence (test name, numbers, command).
2. Tick the box in `tasks/ROADMAP.md`; move the card to Done on `tasks/BOARD.md` (the roadmap page picks this up automatically in the same commit).
3. If the next step needs the owner (review, data, decision), move to Review or Blocked and say what is needed.
4. When Ready has fewer than 3 cards, pull the next tasks from the current phase of `tasks/ROADMAP.md`.

## End of session (or when tokens are running low)
Append to `tasks/WORKLOG.md`:
`## YYYY-MM-DD HH:MM · <agent/model> · <task id>`
then Did / Not finished / Next step / Problems / Commits. Commit and push.
If push fails, stop and write the reason on the card.

## Rules
- Code, comments, commits and technical docs in English. User guides and README in English and Persian.
- Always reply to the owner in English in conversations.
- Never commit secrets or real customer data. Use synthetic sample data. Never paste real business data into an agent session.
- Never force-push or rewrite published history.
- Releases are not part of the task workflow: never create release tasks, release tags or GitHub releases. Version/release notes in `docs/` are optional documentation and are never gated on publication.
- Prices, stock and shelf codes come from the database. A language model never generates or calculates them.
- Restricted fields (e.g. purchase price) are filtered on the server before results reach a model or a client.
- Must run on CPU only.
- Every change to retrieval reports metrics before and after (once Phase 4 exists).
- New ideas go to `tasks/BACKLOG.md`. Changing the stack needs an ADR and the owner's approval.
- Every task-state change updates `tasks/BOARD.md` / `tasks/ROADMAP.md` / `tasks/BACKLOG.md` in the same commit as the work; the `/roadmap` page is generated from them and is never edited by hand.
- You have full access to the owner's Chrome through the OpenCode browser plugin: tasks with a visible result must be visually verified in the browser before being marked done, so the owner can see the result there.
- You are authorized to run Docker and `docker compose` on the owner's machine (build, start, stop, logs) for development and verification; run the stack yourself instead of asking the owner to run it.
