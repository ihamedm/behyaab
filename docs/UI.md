# Behyaab · UI Design Brief

> **Purpose of this document.** Hand this file to a design AI agent (or human
> designer). It contains everything needed to produce a complete UI/UX design
> for Behyaab. The design files produced in response should be dropped back
> into this repository under `docs/design/` (structure defined in
> "Deliverables" below). An engineering agent will then apply them to the
> implementation.

---

## 1 · What Behyaab is

**Behyaab (بهیاب)** — open-source, self-hosted **Persian semantic search and
RAG core**. Tagline (Persian): «جست‌وجوی مفهومی روی داده‌های وب‌سایت شما، همیشه به‌روز»
("Semantic search over your website data, always up to date").

A business connects its data (Excel/CSV import, push API, or website crawler);
Behyaab normalizes, chunks and embeds it, keeps it fresh (a new item is
searchable within ~60 seconds), and serves two faces:

1. **Search API** — hybrid (semantic + lexical + part-code) results as JSON.
2. **Chat widget** — cited generated answers embedded on a customer's site.

Around these: an **admin dashboard**, an **analytics panel**, a **visual
workflow editor** (v1.1), and a **read-only roadmap page** that already exists.

**Primary user personas**

| Persona | Language | What they do |
|---|---|---|
| **Shop seller** (main demo: electronics parts shop) | Persian, colloquial typing, mixed Latin codes in Persian text | Searches tens of thousands of parts by vague descriptions: «رگولاتور ۵ ولت کوچیک داریم؟» |
| **Site visitor / end customer** | Persian | Chats with the widget, asks about policies, products |
| **Admin / owner** | Persian (English-literate) | Manages collections, field mapping, imports, model providers, watches analytics |
| **Developer** | English or Persian | Uses the API/SDKs; reads docs |

**Critical fact for design:** results contain hard data (price, stock, shelf
code) that comes **only from the database** — the UI must present numbers as
plain, unambiguous, easily-scanned values, never as generated prose.

---

## 1.5 · Design system in use: Kashi (P11.1)

Since P11.1 the implemented UI is built on the open-source Kashi design
system (MIT, `kashi.sepantapouya.com`), vendored locally:

- `src/behyaab/static/kashi/kashi.css` — full Kashi component styles
  (cascade layers, so project CSS wins where needed) plus the Kashi and
  Vazirmatn fonts (`static/kashi/fonts/`, OFL).
- `src/behyaab/static/brand.css` — Behyaab brand layer: maps
  `--k-brand-*` to Kashi's Lajvard (lapis) scale, tunes radius/density,
  aliases the legacy `tokens.css` variables onto Kashi tokens (transitional
  migration), and defines the app shell glue (`kx-*` classes).
- `src/behyaab/ui.py` — the single page shell: Kashi side nav
  (`.k-sidenav`, permission-aware, grouped), sticky top bar
  (`.k-navbar`), page head (`.kx-page-head`), avatar, theme toggle and
  language switch. All dashboard pages render through it.
- New markup uses Kashi classes directly (`.k-btn`, `.k-card`, `.k-table`,
  `.k-field`, `.k-input`, `.k-badge`, `.k-alert`, `.k-empty`, `.k-dl`,
  `.k-avatar`, …). Legacy classes (`.card`, `.btn`, `.badge`, …) are
  restyled to Kashi metrics/tokens so unconverted pages stay consistent.
- Light theme first: `theme.js` always sets `data-theme` on `<html>`
  (default light, system dark respected, persisted in localStorage).
- RTL-first with logical properties; Latin codes stay LTR islands.

## 2 · Current implementation state (what exists today)

- **Backend:** Python 3.12 + FastAPI (`src/behyaab/`), PostgreSQL + pgvector,
  background worker, Docker Compose. CPU-only.
- **Roadmap page:** `GET /roadmap` — read-only, server-rendered, Persian, RTL,
  Trello-style. Built live from `tasks/BOARD.md`, `tasks/ROADMAP.md`,
  `tasks/BACKLOG.md` by `src/behyaab/roadmap.py` (single HTML response with
  inline CSS; see its `_CSS` block for the current look). This page is the
  first real surface to design properly.
- **Frontend plans (not built yet):**
  - Dashboard: **React + TypeScript** (Vite), React Flow for the workflow
    editor (Phase 9).
  - Chat/search widget: **Preact + Shadow DOM**, embeddable with one line +
    iframe, RTL.
  - Seller search page (Demo 1): part name, part number, shelf, purchase
    price (role-restricted), sale price.

**Implication:** the design system must be defined before the React app is
built, so it can be implemented as tokens + shared components from day one.

---

## 3 · Design principles (non-negotiable)

1. **RTL-first.** Every screen is designed right-to-left as the primary
   direction. Latin text (part codes like `78L05`, `AMS1117-5.0`) appears
   isolated LTR islands (`unicode-bidi: isolate`), never reversed.
2. **Persian-first typography.** Primary Persian font: **Vazirmatn**
   (open-source, OFL) with fallbacks. Numbers shown to Persian users use
   Persian digits (۰۱۲۳۴۵۶۷۸۹); part codes, IDs, monospace values stay Latin.
   The UI must ship the font self-hosted (no CDN dependency).
3. **Data > decoration.** This is a tool people use to find a part in
   seconds. Dense but calm tables, strong scannability, zero marketing
   flourishes inside product surfaces.
4. **CPU-light, fast.** No heavy animations, no parallax, minimal JS on
   server-rendered pages. Interaction feedback within 100 ms; skeletons, not
   spinners where possible.
5. **Trust through citations.** Generated answers always show their sources
   (links/chips); restricted data never appears for unauthorized roles.
   Design the "no answer / نمی‌دانم" state as a first-class, friendly state.
6. **Light theme first**, dark theme as a complete parallel token set (not an
   afterthought inversion).
7. **Bilingual-ready.** All UI strings in Persian; the same layout must work
   mirrored (LTR English) for the future en locale. Keep icons
   direction-neutral or provide mirrored variants.
8. **Accessible:** WCAG 2.1 AA contrast, keyboard navigable, visible focus.

---

## 4 · Surfaces to design

Design each surface at desktop (≥1280px), tablet (768px) and mobile (360px).

### 4.1 Roadmap page (`/roadmap`) — priority: HIGH
Currently server-rendered (see section 2). Redesign as a clean status page:
overall progress summary, kanban columns (در حال انجام / آماده / در انتظار
بصارت مالک / مسدود / انجام‌شده), phase cards with per-phase progress, backlog
grid. Read-only, no interactivity required beyond hover states. This page is
the reference implementation of the design system in pure HTML/CSS.

### 4.2 Seller search page (Demo 1) — priority: HIGH
Single-purpose internal tool for the parts shop:
- Prominent search input (Persian, handles mixed Latin codes, ZWNJ, colloquial
  spelling; show a normalized-query hint).
- Results **table**: قطعه (part + package e.g. TO-92), شماره قطعه (monospace
  code chip), قفسه (shelf), موجودی (stock), قیمت خرید (purchase price — only
  when role allows), قیمت فروش (sale price, computed by rule).
- Facet filters: in-stock, category, package type.
- Empty and zero-result states with suggested alternative queries.
- Query latency and "indexed X seconds ago" freshness indicator.

### 4.3 Chat widget (embeddable) — priority: MEDIUM
Preact + Shadow DOM, ~320px wide floating panel (bottom corner, RTL), plus
iframe mode. States: greeting, streaming answer with citation chips,
"نمی‌دانم" (I don't know), sources list, follow-up suggestions, error, and a
data-privacy notice. Must look at home on arbitrary customer sites → neutral
palette + brand-accent variable, fully themable via CSS custom properties.

### 4.4 Admin dashboard — priority: MEDIUM (Phase 6)
- **Login** and role switcher (admin / seller / viewer).
- **Collections & fields:** table of collections; field-mapping editor
  (searchable / filterable / returned / restricted toggles per column).
- **Imports:** file upload, column mapping preview, job status list with
  retry.
- **Model providers:** provider list, API key entry (masked), fallback order
  drag list, spend limit.
- **Search & chat playground:** side-by-side query → results / answer.
- **Analytics:** top queries, zero-result queries, clicks, latency, cost,
  fallback rate, index freshness (simple charts; prefer light SVG charts over
  a heavy charting lib).
- **Workflow editor (v1.1, Phase 9):** React Flow canvas, node palette
  (input, rewrite, search, filter, condition, rerank, generate, reply, HTTP),
  per-node config drawer, test-run trace panel. Design node visuals and the
  trace timeline carefully — this is the most complex screen. The editor
  canvas and node visuals are implemented in `frontend/workflows/` (P9.5,
  served from `/static/workflows/`) using `tokens.css`; the test-run trace
  panel, node status highlights and version history page landed with P9.6.

### 4.5 Landing/docs (public site) — priority: LOW
One-page explanation with the three demo scenarios; bilingual (fa primary).
Only after the product surfaces are done.

---

## 5 · Design system requirements

Produce a token-based system (CSS custom properties + equivalent JSON, so the
React app and the server-rendered pages share one source):

- **Color:** neutral scale, one primary accent, semantic colors for done /
  doing / blocked states, error/warning/success. Both light and dark sets.
  No gradients in product surfaces.
- **Typography scale:** Vazirmatn 400/600/800; sizes 11–26px product,
  display scale for landing; Persian line-height ≥ 1.7.
- **Spacing & radius & elevation:** 4px base grid; small radii (6–12px);
  shadows minimal (one soft level).
- **Components (spec each):** button (primary/secondary/ghost/destructive),
  input, search box, select, table, badge, chip (code chip, citation chip),
  card, progress bar, empty state, toast, tooltip, modal/drawer, tabs,
  pagination, skeleton, kanban column, node (workflow), avatar.
- **Icons:** outline set, direction-neutral, 16/20/24px, inline SVG (no icon
  font). Provide a Persian-locale mirror set only where the icon carries
  direction (arrows, "next").
- **Motion:** ≤200 ms, opacity/transform only, reduced-motion respected.

---

## 6 · Deliverables and file structure

Put everything under `docs/design/` in this repository, exactly:

```
docs/design/
  README.md            — index, how the files map to the app, token-to-code notes
  tokens.json          — design tokens as structured JSON (single source of truth)
  tokens.css           — the same tokens as CSS custom properties (light + dark)
  components.md        — per-component spec: anatomy, states, RTL notes, a11y
  screens/             — mockups per surface (roadmap, search, widget, dashboard, workflows)
    roadmap.html       — static high-fidelity HTML+CSS mock (pure, no JS, no external deps)
    seller-search.html
    chat-widget.html
    dashboard-*.html
    workflows.html
  assets/
    fonts/             — Vazirmatn woff2 (OFL) + @font-face css
    icons/             — SVG icon set
  screenshots/         — PNG exports of every screen, desktop + mobile, light + dark
```

Rules for the files:

- Mockups are **self-contained HTML+CSS** (inline or relative assets only,
  no CDN, no build step, no JS frameworks) so they can be opened directly and
  diffed, then ported into FastAPI templates / React components.
- All visible UI text in mockups: **Persian**. Use realistic sample data from
  the demos (e.g. `78L05 بسته TO-92 · B-14 · موجودی ۱۲۰`), including
  restricted-field examples marked with a role badge.
- Include both light and dark variants (separate files or `[data-theme]`).
- Name files exactly as listed; extra screens follow the same pattern
  (`dashboard-imports.html`, `dashboard-playground.html`, …).

---

## 7 · Integration contract (how engineering will use the files)

- `tokens.json` → source for a generated `tokens.css` consumed by the FastAPI
  server-rendered pages and the React dashboard; the widget gets the same
  tokens scoped inside its Shadow DOM.
- Each `screens/*.html` maps 1:1 to a route/component:
  `roadmap.html` → `GET /roadmap`; `seller-search.html` → Demo 1 page;
  `chat-widget.html` → widget build; `dashboard-*.html` → React screens;
  `workflows.html` → React Flow editor theming and node components.
- The roadmap page will be redesigned first, directly in
  `src/behyaab/roadmap.py`, as the pilot of this system.
- Icons land in `src/behyaab/static/icons/` (server pages) and
  `dashboard/src/assets/icons/` (React app); fonts self-hosted in
  `static/fonts/`.

---

## 8 · Reference material inside this repo

- `docs/ARCHITECTURE.md` — system design, data model, security rules.
- `docs/PROPOSAL.md` — full Persian proposal: personas, demo scenarios,
  example queries and result tables (use its sample data for mockups).
- `tasks/ROADMAP.md` — phases and tasks (defines roadmap-page content).
- `src/behyaab/roadmap.py` — the current roadmap page HTML/CSS to redesign.
- `docs/DEVELOPMENT.md` — working rules (Persian UI, English code).

---

## 9 · Acceptance checklist (how we judge the returned design)

- [ ] Token files valid, complete (light + dark), and consistent between
      JSON and CSS.
- [ ] Every screen in section 4 has a high-fidelity mock at desktop + mobile,
      light + dark.
- [ ] All product UI text is Persian; no lorem ipsum; realistic sample data.
- [ ] Latin codes isolated LTR inside RTL text everywhere.
- [ ] WCAG AA contrast verified for both themes.
- [ ] Mockups open offline with zero external requests.
- [ ] Component specs cover states (default, hover, focus, active, disabled,
      loading, empty, error) and RTL/LTR notes.
- [ ] File structure matches section 6 exactly.
