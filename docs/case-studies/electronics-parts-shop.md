# Case study: electronics parts shop

Live demo: `/seller/e972a3b5-c820-4472-a8a4-b05b87ef4715?q=رگولاتور پنج ولت`
(also linked from `/demo`; the customer catalogue is at
`/seller/47e07213-fead-4609-8244-b3d30ec2ad81?q=LM2596`).

## Problem

An electronics shop sells thousands of parts (regulators, capacitors,
microcontrollers, connectors, soldering supplies) with columns such as part
name, part number, shelf, stock, purchase price and sale price. Three things
make search hard:

1. Customers and junior staff query with vague Persian («رگولاتور پنج ولت»),
   colloquial forms, Finglish, typos or a mix of Persian and Latin part codes
   (`LM2596`, `AMS1117-5.0`, `78L05`).
2. The answer must respect the shop's role rules: sale price is computed from
   purchase price by role, and purchase price must never reach customers,
   resellers or a language model.
3. Price and stock changes happen constantly; re-embedding unchanged text is
   wasteful, while new parts must become findable within about a minute.

## Solution

**Data model and import.** A collection has field flags (`searchable`,
`filterable`, `returned`, `restricted`). The 12-column shop schema marks
`purchase_price` as `restricted`; restricted fields are excluded from indexed
chunks and from every result returned to public keys. Excel/CSV files are
imported through the dashboard with column mapping or `python -m
behyaab.importer`; unchanged rows are skipped using a JSONB `IS DISTINCT FROM`
update and only new/changed searchable rows enqueue indexing jobs. The
synthetic 21,000-row catalogue (`python -m behyaab.catalogue`) and the
5,000-row customer sample push through the same API.

**Indexing.** The worker claims jobs with `FOR UPDATE SKIP LOCKED`, hashes the
normalized searchable text, chunks it (600 chars with overlap) and stores
vectors from the local CPU model `Xenova/multilingual-e5-small` (384d). A
price-only upsert changes the database row and enqueues a job, but the content
hash matches so no new embedding is computed.

**Retrieval.** One shared `execute_search` path powers the API, seller page,
directory page and playground:

- Persian normalization (`ی/ک`, alef/heh variants, ZWNJ, digits, diacritics)
  and number-word expansion (`پنج` → `5`);
- query rewriting with a 341-entry alias dictionary and 13 synonym groups:
  Finglish transliterations, colloquial frames, English/loanword forms and
  spelling variants become canonical Persian, while dotted/hyphenated part
  codes are protected from replacement;
- hybrid fusion of vector cosine ranking and lexical ranking (PostgreSQL FTS
  words, word trigrams, exact part-code ×3 and fuzzy code ×2) with weighted
  RRF `k = 60`, vector 1× + lexical 2× by default (P4.5/P4.8);
- optional CPU cross-encoder reranker (`BAAI/bge-reranker-v2-m3-int8`) behind
  `rerank: true`, off by default while its benchmark is blocked;
- server-side field filtering: public keys never receive `purchase_price`;
  only returned, non-restricted fields are exposed.

**Seller page and pricing rules.** `/seller/{collection_id}` renders a Persian
RTL table (name, part code, shelf, purchase price, sale price) with a role
selector (`seller`, `customer`, `reseller`). Sale price is always computed in
`pricing.py` from the database purchase price using a role markup (seller 50%,
customer 45%, reseller 25%) and rounded up to 1,000 toman; purchase price is
hidden for customer and reseller roles. A price is never produced by a model.

**Feedback for tuning.** Seller queries with zero lexical matches are recorded
as `search_failed` events even when vector neighbours return rows, so the shop
can review failed queries later; search results also feed analytics (top and
zero-result queries, clicks, ratings).

## Results and evidence

- **Live catalogue integration (P8.3):** 5,000 customer rows pushed through
  `POST /collections/{id}/items/bulk` in five batches (28 s), then indexed by
  the worker to 5,000 items / 5,000 chunks / 5,000 e5-small vectors. Live API
  checks: missing key → 401, foreign collection → 404, public filter on
  `purchase_price` → 422, restricted key sees `purchase_price` in 10/10 rows,
  a synthetic new part became searchable in **3.426 s**, and a price-only
  update left `content_hash`/chunks/vectors unchanged while the restricted key
  saw the new price.
- **Role-based seller page (P3.3):** verified in the browser for the 5,000-row
  demo collection: «رگولاتور پنج ولت» returns regulator rows, customer and
  reseller views drop the purchase price column and show their computed rule
  (45%/25%); the seller view shows all five columns.
- **Query rewriting (P4.7):** on 300 dev variant questions over the 180
  synthetic business listings (60 per style, e5-small, hybrid 1:1 at the
  time), the dictionary lifted overall MRR from **0.8174 to 0.9611** and
  R@10 from **0.8883 to 1.0000**; Finglish MRR went from **0.1898 to 0.9583**
  and R@10 from **0.4417 to 1.0000** — the largest single retrieval gain in
  Phase 4. The same rewriting rules apply to parts queries.
- **Fusion defaults (P4.5/P4.8):** weighted RRF at vector 1× + lexical 2×
  scored MRR **0.8229** / nDCG@10 **0.8357** vs 1:1 **0.8115 / 0.8277** and
  vector-only **0.7585 / 0.7863** on 600 listings variants.
- **Embedding choice (P4.4):** e5-small beat MiniLM and static MRL on Persian
  quality (MRR 0.7585 vs 0.4624 / 0.7387 vector mode) at 384 dimensions.
- **Freshness and change-only indexing (P1.7):** a pushed item was indexed and
  found by SQL vector search in under 60 s in tests; price-only updates made
  no embed call and kept chunks intact.
- **Answer grounding (P5.6):** the offline evaluation smoke run over 24
  synthetic answerable/unanswerable cases scored status accuracy 1.0,
  faithfulness 1.0, citation coverage/validity 1.0, false-refusal rate 0.0 and
  refusal rate 1.0 with the deterministic scripted provider.

## Lessons and limitations

- Separating retrieval from generation keeps search fast and cheap; the shop
  can run without any language model and still return the authoritative
  database fields.
- Passing role/price logic through code and server-side field filtering is
  required for trust: a prompt alone cannot guarantee that a purchase price is
  not leaked.
- Finglish and mixed-code queries dominate the hard cases; the dictionary is
  data (`src/behyaab/data/query_dictionary.json`) and can be extended per
  deployment with `BEHYAAB_QUERY_DICTIONARY`.
- The full 21,000-part corpus benchmark and the CPU reranker benchmark were
  not completed on the 2-core reference host; both are recorded as blocked
  work with exact rerun commands in `tasks/BOARD.md` (P4.6/P5.2).
