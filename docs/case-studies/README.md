# Behyaab case studies

Two practical, synthetic-data case studies behind the v1.0 demos:

| Case study | Problem | Where to see it live |
|---|---|---|
| [Electronics parts shop](electronics-parts-shop.md) | A seller cannot find parts by vague Persian, Finglish or mixed part-code queries; roles must not see purchase price. | `/seller/e972a3b5-c820-4472-a8a4-b05b87ef4715?q=رگولاتور پنج ولت` |
| [City business directory](city-business-directory.md) | Visitors describe a need in everyday Persian; the directory must rank relevant businesses, filter by area/category and optionally cite a short recommendation. | `/directory` |

All data in the repository and in the demos is synthetic. Numbers come from
the benchmarks under `benchmarks/results/` and the live checks recorded in
`tasks/WORKLOG.md`; the reference machine is a low-end 2015 Intel 2-core
laptop (CPU-only Docker container). Measurements that need heavier hardware
(the full 21,000-part corpus comparison and the local reranker benchmark)
remain listed as blocked work in `tasks/BOARD.md`.
