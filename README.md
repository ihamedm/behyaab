# Behyaab

**Semantic search over your website data, always up to date.**

Behyaab (بهیاب) is an open-source, self-hosted Persian semantic search and RAG core. It indexes your business data — pushed via API, crawled from your site, or imported from Excel/CSV — and makes it searchable within about a minute, in natural Persian.

Two main outputs: a **search API** and a **cited chat widget**. A visual workflow builder and an analytics dashboard complete the picture. The research focus is Persian retrieval quality.

## How it works

```
Sources (push API · crawler · Excel/CSV · database)
   -> change detection -> queue -> normalize, chunk, embed -> index
Query -> understand -> hybrid search + filters -> rerank -> permission filter
   -> results (API)  and/or  cited answer (chat)
```

- **Always up to date:** a new item is searchable within 60 seconds. Price and stock changes are plain database writes — no re-embedding.
- **Hybrid search:** semantic + lexical + part-number/code matching, fused with RRF, optional reranker.
- **Numbers come from the database:** prices, stock and shelf codes are never generated or calculated by a language model.
- **Field-level access control:** restricted fields (e.g. purchase price) are filtered on the server before reaching any model or public client.
- **CPU only:** local embeddings; generation falls back from cloud provider to local model to results-only.

## Stack

Python 3.12 · FastAPI · PostgreSQL + pgvector · background worker · Ollama / llama.cpp · React + TypeScript dashboard · Preact + Shadow DOM widget · Docker Compose.

## Status

v1.0: data core, hybrid Persian search, cited streaming answers with conversation memory, bilingual dashboard, embeddable widget, crawler, analytics, city directory demo and electronics shop demo. See `docs/RELEASE_v1.0.md` for release notes and case studies `docs/case-studies/`; previous notes: `docs/RELEASE_v0.2.md`, `docs/RELEASE_v0.1.md`. Retrieval quality: `docs/TECHNICAL_REPORT.md`, benchmarks `benchmarks/README.md`. Roadmap: `tasks/ROADMAP.md` · Architecture: `docs/ARCHITECTURE.md` · Proposal (Persian): `docs/PROPOSAL.md` · Project rules: `docs/DEVELOPMENT.md`.

## Development

This repository is developed with AI agents under a kanban protocol defined in `AGENTS.md`. Task board: `tasks/BOARD.md`, history: `tasks/WORKLOG.md`.

User guide: `docs/GUIDE.md` · Contributing: `CONTRIBUTING.md` · Demo site: `http://localhost:8000/demo` · API reference and runnable examples: `docs/API.md`, `examples/search.py`, `examples/search.js`, `examples/push_items.py`. Generation providers: `docs/GENERATION.md`. Embeddable widget: `docs/WIDGET.md`. Backup, restore and upgrade: `docs/OPERATIONS.md`. Interactive Swagger UI: `http://localhost:8000/docs`.

## License

Apache-2.0 for code (see `LICENSE`). Benchmark data: CC BY 4.0.

---

# بهیاب

**جست‌وجوی مفهومی روی داده‌های وب‌سایت شما، همیشه به‌روز.**

بهیاب یک هسته‌ی متن‌باز و self-host برای جست‌وجوی مفهومی فارسی و RAG است. داده‌ی کسب‌وکار شما را — از طریق API، خزنده یا فایل اکسل/CSV — نمایه می‌کند و حدود یک دقیقه بعد قابل جست‌وجو می‌سازد، به زبان فارسیِ روزمره.

دو خروجی اصلی: **API جست‌وجو** و **چت‌بات با ذکر منبع**. جریان کار بصری و پنل آمار نیز در نسخه‌های بعدی اضافه می‌شوند. تمرکز پژوهشی پروژه، کیفیت بازیابی فارسی است.

## ویژگی‌ها

- **همیشه به‌روز:** هر قلم تازه در کمتر از ۶۰ ثانیه قابل جست‌وجو می‌شود. تغییر قیمت و موجودی نیازی به embedding دوباره ندارد.
- **جست‌وجوی ترکیبی:** معنایی، واژگانی و تطبیق کد قطعه با هم.
- **عدد از پایگاه داده:** قیمت، موجودی و قفسه را مدل تولید یا محاسبه نمی‌کند.
- **کنترل دسترسی در سطح فیلد:** فیلدهای محرمانه پیش از رسیدن به مدل یا کاربر عمومی حذف می‌شوند.
- **فقط CPU:** embedding محلی؛ برای تولید متن اول ابری، بعد محلی، در نهایت فقط نمایش نتایج.

## وضعیت

نسخه ۱٫۰: هستهٔ داده، جست‌وجوی ترکیبی فارسی، پاسخ‌های استناددار جریانی با حافظهٔ گفت‌وگو، داشبورد دوزبانه، ویجت قابل جاسازی، خزنده، آمار، دموی دایرکتوری شهر و دموی فروشگاه قطعات. یادداشت انتشار: `docs/RELEASE_v1.0.md` و داستان‌های موفقیت `docs/case-studies/`؛ نسخه‌های پیشین: `docs/RELEASE_v0.2.md`، `docs/RELEASE_v0.1.md` · کیفیت بازیابی: `docs/TECHNICAL_REPORT.md` و بنچمارک‌ها `benchmarks/README.md` · نقشه راه: `tasks/ROADMAP.md` · معماری: `docs/ARCHITECTURE.md` · پروپوزال کامل: `docs/PROPOSAL.md` · قوانین توسعه: `docs/DEVELOPMENT.md`.

راهنمای کاربر (فارسی): `docs/GUIDE.fa.md` · راهنمای کاربر (انگلیسی): `docs/GUIDE.md` · مشارکت: `CONTRIBUTING.md` · سایت دمو: `http://localhost:8000/demo` · مستندات API و نمونه‌های اجرایی: `docs/API.md`، `examples/search.py`، `examples/search.js`، `examples/push_items.py`. ارائه‌دهندگان تولید متن: `docs/GENERATION.md`. ویجت قابل جاسازی: `docs/WIDGET.md`. پشتیبان‌گیری، بازیابی و ارتقا: `docs/OPERATIONS.md`. رابط Swagger: `http://localhost:8000/docs`.

## مجوز

کد با مجوز Apache-2.0 و داده‌های بنچمارک با CC BY 4.0 منتشر می‌شوند.
