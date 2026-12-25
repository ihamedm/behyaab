"""Read-only Persian roadmap page served at GET /roadmap.

Renders the kanban board, roadmap phases and backlog live from
tasks/BOARD.md, tasks/ROADMAP.md and tasks/BACKLOG.md, so any commit to those
files updates the page without touching this module.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from fastapi.responses import HTMLResponse

from behyaab.config import settings

DEFAULT_TASKS_DIR = Path(__file__).resolve().parent.parent.parent / "tasks"


def _tasks_dir() -> Path:
    if settings.tasks_dir:
        return Path(settings.tasks_dir)
    cwd_tasks = Path.cwd() / "tasks"
    if cwd_tasks.is_dir():
        return cwd_tasks
    return DEFAULT_TASKS_DIR


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _fa_digits(value: object) -> str:
    table = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    return str(value).translate(table)


# Board column headers in BOARD.md -> Persian label.
COLUMN_LABELS = {
    "Doing": "در حال انجام",
    "Ready": "آماده",
    "Review": "در انتظار بررسی مالک",
    "Blocked": "مسدود",
    "Done": "انجام‌شده",
}

COLUMN_ORDER = ["Doing", "Ready", "Review", "Blocked", "Done"]

# Phase names in ROADMAP.md -> Persian.
PHASE_NAMES_FA = {
    "Foundation": "پایه‌گذاری",
    "Data core and live indexing": "هسته‌ی داده و نمایه‌سازی زنده",
    "Search API": "API جست‌وجو",
    "Demo 1: electronics shop": "دموی ۱: فروشگاه لوازم الکترونیک",
    "Persian retrieval quality": "کیفیت بازیابی فارسی",
    "Answers and chat": "پاسخ‌ها و چت",
    "Dashboard and widget": "داشبورد و ویجت",
    "Analytics": "آمار و تحلیل",
    "Demo 2 and v1.0": "دموی ۲ و نسخه ۱٫۰",
    "v1.1 visual workflows": "جریان‌های کاری بصری نسخه ۱٫۱",
    "v1.2 verified answers": "پاسخ‌های راستی‌آزمایی‌شده نسخه ۱٫۲",
}

# Owner-blocked board cards -> Persian text after "Owner: ".
OWNER_CARDS_FA = {
    "sample of the shop's Excel columns (fake values), needed for P3.1": (
        "نمونه ستون‌های اکسل فروشگاه (مقادیر ساختگی)، لازم برای P3.1"
    ),
}

# Task id -> Persian title (kept in English in ROADMAP.md/BOARD.md per rules).
TASKS_FA = {
    "P0.1": "ریپوی عمومی، لایسنس Apache-2.0، README (انگلیسی/فارسی)، فایل‌های ایجنت",
    "P0.2": "اسکلت FastAPI، تنظیمات، لاگ و health",
    "P0.3": "Docker Compose (api، worker، postgres)",
    "P0.4": "CI (لینت، تست، بیلد) و اسکن سکرت",
    "P0.5": "ADRها: پشته، صف، ماشین مرجع",
    "P0.6": "صفحه رودمپ فارسی در /roadmap (برد، فازها و بک‌لاگ زنده)",
    "P1.1": "نرمال‌ساز فارسی",
    "P1.2": "مدل داده و مهاجرت‌ها با پرچم‌های فیلد",
    "P1.3": "رابط embedding و مدل محلی CPU (پس از مقایسه ۳ مدل، ADR)",
    "P1.4": "API آیتم‌ها: upsert، delete، bulk",
    "P1.5": "worker: هش، chunk، embed، retry، وضعیت job",
    "P1.6": "ایمپورتر اکسل/CSV با نگاشت ستون",
    "P1.7": "تست تازگی: آیتم تازه در ۶۰ ثانیه قابل جست‌وجو؛ تغییر قیمت بدون embedding دوباره",
    "P2.1": "جست‌وجوی برداری با فیلتر",
    "P2.2": "تطبیق واژگانی، تری‌گرام و کد قطعه",
    "P2.3": "ادغام ترکیبی (RRF)",
    "P2.4": "کلیدهای API، دسترسی‌ها، فیلتر فیلدهای محرمانه",
    "P2.5": "مستندات API و مثال Python/JS",
    "P3.1": "کاتالوگ مصنوعی (۲۰٬۰۰۰+ قطعه) به شکل اکسل واقعی",
    "P3.2": "صفحه جست‌وجوی فروشنده: نام، شماره قطعه، قفسه، قیمت خرید، قیمت فروش",
    "P3.3": "قوانین قیمت فروش در کد (درصد سود، رُند)، بر اساس نقش",
    "P3.4": "پرس‌وجوهای مبهم: «رگولاتور پنج ولت»، کدهای لاتین در متن فارسی",
    "P3.5": "ورود داده واقعی به‌صورت محلی (خارج از git) و جمع‌آوری پرس‌وجوهای ناموفق فروشنده",
    "P3.6": "انتشار نسخه ۰٫۱، ویدئوی دمو، اولین پست",
    "P4.1": "مجموعه سؤال (۲۰۰+) با نتایج طلایی برای قطعات و آگهی‌ها؛ تقسیم dev/test",
    "P4.2": "گونه‌ها: رسمی، محاوره، فینگلیش، غلط املایی، نیم‌فاصله",
    "P4.3": "گزارش یک‌دستوری: Recall@k، MRR، nDCG، تأخیر؛ مجموعه کوچک در CI",
    "P4.4": "مقایسه مدل‌های embedding",
    "P4.5": "مقایسه روش‌های واژگانی و وزن‌های ادغام",
    "P4.6": "ریری‌رنکر: کیفیت در برابر تأخیر CPU",
    "P4.7": "بازنویسی پرس‌وجو، واژه‌نامه مترادف و نام‌های مستعار",
    "P4.8": "تعیین پیش‌فرض‌ها و انتشار بنچمارک و گزارش فنی",
    "P5.1": "رابط تولید متن و ارائه‌دهنده ابری سازگار با OpenAI",
    "P5.2": "آداپتور مدل محلی و بنچمارک روی ماشین مرجع",
    "P5.3": "زنجیره جایگزینی: ابر، محلی، فقط نتایج",
    "P5.4": "پاسخ‌های مستند و استریم‌شده و «نمی‌دانم»",
    "P5.5": "حافظه گفتگو و بازنویسی پرسش‌های پیرو",
    "P5.6": "ارزیابی وفاداری و امتناع",
    "P5.7": "لاگ توکن، هزینه و تأخیر؛ سقف هزینه. انتشار نسخه ۰٫۲",
    "P6.1": "ورود و نقش‌ها",
    "P6.2": "مجموعه‌ها، نگاشت فیلد، import، وضعیت job",
    "P6.3": "ارائه‌دهندگان مدل با کلید رمزنگاری‌شده و ترتیب جایگزینی",
    "P6.4": "محیط آزمون جست‌وجو و چت",
    "P6.5": "ویجت راست‌به‌چپ (جست‌وجو و چت)، نصب یک‌خطی، iframe",
    "P6.6": "خزنده وب‌سایت با sitemap و همگام‌سازی زمان‌بندی‌شده، محافظت SSRF",
    "P6.7": "رابط فارسی/انگلیسی",
    "P7.1": "مدل رویداد و تنظیم نگهداری؛ پوشاندن داده‌های شخصی",
    "P7.2": "پرس‌وجوهای پرتکرار، بدون نتیجه، کلیک‌ها، امتیازها",
    "P7.3": "تأخیر، هزینه، نرخ جایگزینی، تازگی ایندکس",
    "P8.1": "دموی ۲: دایرکتوری کسب‌وکارهای شهر با داده ساختگی؛ جست‌وجوی نیازمحور، فیلتر منطقه و دسته",
    "P8.2": "پیشنهاد کوتاه تولیدشده بالای نتایج، مستند",
    "P8.3": "اتصال مشتری از طریق API (با اجازه کتبی برای داده)",
    "P8.4": "تست امنیت و بار؛ راهنمای پشتیبان‌گیری، بازیابی و ارتقا",
    "P8.5": "راهنماها (انگلیسی، فارسی)، CONTRIBUTING، سایت دمو",
    "P8.6": "انتشار نسخه ۱٫۰ و نوشتن مطالعه‌های موردی",
    "P9.1": "ADR: اسکیمای JSON جریان کار و قرارداد نود",
    "P9.2": "اجراکننده بدون چرخه، با timeout و محدودیت",
    "P9.3": "نودها: ورودی، بازنویسی، جست‌وجو، فیلتر، شرط، ریری‌رنک، تولید، پاسخ",
    "P9.4": "نود HTTP با allow-list و محافظت SSRF",
    "P9.5": "ویرایشگر کشیدن‌و‌رهاکردن (React Flow) و اعتبارسنجی",
    "P9.6": "اجرای آزمایشی با ردگیری هر نود؛ نسخه‌بندی",
    "P9.7": "قالب‌های دو دمو؛ آمار هر جریان کار",
    "P10.1": "بررسی آشکارسازهای موجود",
    "P10.2": "مجموعه‌داده ادعا/شواهد فارسی با بازبینی انسانی",
    "P10.3": "خطوط پایه، سپس یک راستی‌آزما کوچک CPU",
    "P10.4": "هایلایت جملات پشتیبانی‌نشده؛ انتشار مجموعه‌داده، مدل و گزارش",
}


# Backlog category headers -> Persian.
BACKLOG_CATEGORIES_FA = {
    "Connectors": "اتصال‌ها",
    "Product": "محصول",
    "Research": "پژوهش",
    "Engineering": "مهندسی",
}

# Backlog items -> Persian.
BACKLOG_ITEMS_FA = {
    "WordPress/WooCommerce plugin with change webhooks": "افزونه وردپرس/ووکامرس با وبهوک تغییرات",
    "Direct database sync (change data capture)": "همگام‌سازی مستقیم پایگاه داده (CDC)",
    "Telegram and Bale bots": "ربات‌های تلگرام و بله",
    "JS and Python SDKs": "SDK های جاوااسکریپت و پایتون",
    "Search by photo of a part": "جست‌وجو با عکس قطعه",
    "Voice search": "جست‌وجوی صوتی",
    '"Alternative part" suggestions from specifications': "پیشنهاد «قطعه جایگزین» از روی مشخصات",
    "Datasheet ingestion, tables and OCR": "ورود دیتاشیت، جدول‌ها و OCR",
    "Map and distance search for the directory": "جست‌وجوی نقشه و فاصله برای دایرکتوری",
    "Lead capture and operator handoff": "ثبت سرنخ و تحویل به اپراتور",
    "Multi-organisation hosting": "میزبانی چندسازمانی",
    "Fine-tune Persian embeddings and reranker (free cloud GPU)": (
        "ریزتنظیم embedding و ریری‌رنکر فارسی (GPU ابری رایگان)"
    ),
    "Finglish transliteration model": "مدل آوانویسی فینگلیش",
    "Learning to rank from clicks": "یادگیری رتبه‌بندی از کلیک‌ها",
    "Attribute extraction from product names": "استخراج ویژگی از نام محصولات",
    "Agentic multi-step search": "جست‌وجوی چندمرحله‌ای عاملی",
    "GraphRAG for compatible parts": "GraphRAG برای قطعات سازگار",
    "Natural-language questions over tables": "پرسش‌های زبان طبیعی روی جدول‌ها",
    "MCP server": "سرور MCP",
    "Semantic cache": "کش معنایی",
    "Model routing": "مسیریابی مدل",
    "Quantized vectors and larger-scale tests": "بردارهای کوانتیده و تست‌های مقیاس بزرگ‌تر",
    "OpenTelemetry tracing": "ردیابی OpenTelemetry",
    "PyPI packages for Persian text and evaluation": "بسته‌های PyPI برای متن فارسی و ارزیابی",
    "Public leaderboard": "جدول امتیازات عمومی",
}


def _parse_board(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            title = stripped[3:].split("(")[0].strip()
            current = title if title in COLUMN_LABELS else None
            if current:
                sections.setdefault(current, [])
        elif current and stripped.startswith("- "):
            item = stripped[2:].strip()
            if item:
                sections[current].append(item)
    return sections


def _parse_phases(text: str) -> list[dict]:
    phases: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## Phase"):
            match = re.match(r"## Phase (\d+) · (.+)$", stripped)
            if match:
                raw_name = match.group(2).strip()
                hours_match = re.search(r"~\s*(\d+)\s*h\)", raw_name)
                hours = hours_match.group(1) if hours_match else None
                name = re.sub(r"\s*\([^()]*~\s*\d+\s*h\)$", "", raw_name).strip()
                current = {
                    "number": match.group(1),
                    "name": name,
                    "hours": hours,
                    "tasks": [],
                }
                phases.append(current)
            else:
                current = None
        elif current is not None and stripped.startswith("- ["):
            done = stripped.startswith("- [x]")
            task = stripped[6:] if done else stripped[5:]
            current["tasks"].append((done, task.strip()))
    return phases


def _parse_backlog(text: str) -> list[tuple[str, list[str]]]:
    categories: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            categories.append((stripped[3:].strip(), []))
        elif categories and stripped.startswith("- ["):
            item = re.sub(r"^- \[[ xX]\]\s*", "", stripped)
            if item:
                categories[-1][1].append(item)
    return categories


def _task_title_fa(task_id: str, fallback: str) -> str:
    return TASKS_FA.get(task_id, fallback)


def _render_roadmap_task(done: bool, raw: str) -> str:
    match = re.match(r"^(P\d+\.\d+)\s+(.*)$", raw)
    if match:
        task_id, rest = match.group(1), match.group(2)
        # Drop the "Done when:" part and everything after it; keep the title.
        title_en = re.split(r"\.?\s*Done when:", rest)[0].strip().rstrip(".")
        title = _task_title_fa(task_id, title_en)
    else:
        task_id = ""
        title = raw
    css = "done" if done else "todo"
    mark = "✓" if done else "○"
    id_html = f'<span class="tid">{_esc(task_id)}</span> ' if task_id else ""
    return (
        f'<li class="{css}"><span class="mark">{mark}</span>'
        f'<span class="task-text">{id_html}{_esc(title)}</span></li>'
    )


def _render_board_card(name: str, item: str) -> str:
    style = {
        "Done": "done",
        "Doing": "doing",
        "Blocked": "blocked",
        "Review": "review",
        "Ready": "todo",
    }.get(name, "todo")
    parts = [part.strip() for part in item.split(" · ") if part.strip()]
    first = parts[0] if parts else item
    task_id = ""
    match = re.match(r"^\[(P\d+\.\d+)\]\s*(.*)$", first) or re.match(
        r"^(P\d+\.\d+)\s+(.*)$", first
    )
    if match:
        task_id, title_en = match.group(1), match.group(2)
        title = _task_title_fa(task_id, title_en)
    elif first.startswith("Owner: "):
        rest = first[len("Owner: ") :]
        title = "مالک: " + OWNER_CARDS_FA.get(rest, rest)
    else:
        title = first
    meta: list[str] = []
    for part in parts[1:]:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", part):
            meta.append(f"تاریخ: {_fa_digits(part)}")
        elif part in ("main", "Doing", "Ready", "Review", "Blocked", "Done"):
            meta.append(f"شاخه: {_esc(part)}")
        elif part.startswith("Next step:"):
            continue
        elif re.match(r"^[A-Za-z0-9_./-]+$", part) and len(meta) == 0:
            meta.append(f"ایجنت: {_esc(part)}")
    id_html = f'<span class="tid">{_esc(task_id)}</span> ' if task_id else ""
    meta_html = f'<div class="meta">{" · ".join(meta)}</div>' if meta else ""
    return f'<div class="card {style}"><div class="card-title">{id_html}{_esc(title)}</div>{meta_html}</div>'


def _render_done_chips(items: list[str]) -> str:
    counts: dict[str, int] = {}
    for item in items:
        match = re.match(r"^\[(P\d+)\.\d+\]", item) or re.match(r"^(P\d+)\.\d+\b", item)
        if match:
            phase = match.group(1)
            counts[phase] = counts.get(phase, 0) + 1
    chips = "".join(
        f'<span class="phase-chip" title="{_esc(phase)}">{_esc(phase)}'
        f" · {_fa_digits(count)}</span>"
        for phase, count in sorted(counts.items(), key=lambda pair: int(pair[0][1:]))
    )
    return (
        f'<div class="phase-chips">{chips}</div>' if chips else '<p class="empty">—</p>'
    )


def _render_column(name: str, items: list[str]) -> str:
    if name == "Done":
        cards = _render_done_chips(items)
    else:
        cards = "".join(_render_board_card(name, item) for item in items)
        if not cards:
            cards = '<p class="empty">—</p>'
    return (
        f'<section class="col col-{name.lower()}">'
        f'<div class="col-head"><h3>{_esc(COLUMN_LABELS[name])}</h3>'
        f'<span class="count">{_fa_digits(len(items))}</span></div>'
        f'<div class="cards">{cards}</div></section>'
    )


def _phase_title_fa(phase: dict) -> str:
    name = PHASE_NAMES_FA.get(phase["name"], phase["name"])
    title = f"فاز {_fa_digits(phase['number'])} · {name}"
    if phase["hours"]:
        title += f" (~{_fa_digits(phase['hours'])} ساعت)"
    return title


_CSS = """
:root { color-scheme: light; --bg:#f3f5f8; --card:#ffffff; --line:#dde2e8; --text:#1b2430; --muted:#687586;
  --blue:#2563eb; --green:#16a34a; --amber:#c98a12; --red:#c2412d; --violet:#7c3aed; }
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: "Vazirmatn", "IRANSans", "Segoe UI", Tahoma, sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.8; padding: 28px 16px 48px; }
.wrap { max-width: 1240px; margin: 0 auto; }
header { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between;
  gap: 16px; margin-bottom: 20px; }
h1 { font-size: 26px; font-weight: 800; letter-spacing: -0.2px; }
.sub { color: var(--muted); font-size: 13px; margin-top: 2px; }
.brand-dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%;
  background: var(--green); margin-inline-end: 8px; vertical-align: middle; }
.summary { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
  padding: 16px 20px; margin-bottom: 28px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }
.summary-top { display: flex; justify-content: space-between; align-items: baseline;
  gap: 12px; font-size: 13px; margin-bottom: 10px; }
.summary-top strong { font-size: 15px; }
.progress { height: 10px; background: #e7ebf0; border-radius: 999px; overflow: hidden; }
.progress > span { display: block; height: 100%; background: var(--green); border-radius: 999px; }
h2 { font-size: 18px; margin: 30px 0 14px; display: flex; align-items: center; gap: 8px; }
h2::before { content: ""; width: 4px; height: 18px; border-radius: 2px; background: var(--blue); }
.board { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; align-items: start; }
.col { background: #e9edf2; border-radius: 12px; padding: 10px; border-top: 3px solid #94a3b8; }
.col-doing { border-top-color: var(--blue); }
.col-ready { border-top-color: var(--amber); }
.col-review { border-top-color: var(--violet); }
.col-blocked { border-top-color: var(--red); }
.col-done { border-top-color: var(--green); }
.col-head { display: flex; justify-content: space-between; align-items: center; padding: 2px 4px 8px; }
.col-head h3 { font-size: 13px; font-weight: 700; color: #334155; }
.count { font-size: 11px; background: #ffffffaa; border-radius: 999px; padding: 1px 8px; color: #475569; }
.cards { display: flex; flex-direction: column; gap: 8px; }
.card { background: var(--card); border-radius: 9px; padding: 9px 11px; font-size: 12.5px;
  box-shadow: 0 1px 2px rgba(15,23,42,.08); border-inline-start: 3px solid #cbd5e1; }
.card.done { border-inline-start-color: var(--green); }
.card.doing { border-inline-start-color: var(--blue); }
.card.review { border-inline-start-color: var(--violet); }
.card.blocked { border-inline-start-color: var(--red); }
.card-title { line-height: 1.7; }
.meta { color: var(--muted); font-size: 11px; margin-top: 3px; }
.phase-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.phase-chip { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px;
  color: #166534; background: #dcfce7; border: 1px solid #bbf7d0; border-radius: 999px;
  padding: 2px 9px; direction: ltr; unicode-bidi: isolate; }
.tid { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px;
  color: #475569; background: #eef2f7; border-radius: 4px; padding: 1px 5px; direction: ltr;
  display: inline-block; unicode-bidi: isolate; }
.empty { color: #94a3b8; font-size: 12px; padding: 4px 6px; }
.phases { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.phase { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
.phase-head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.phase-head h3 { font-size: 14px; }
.phase-stat { color: var(--muted); font-size: 11.5px; white-space: nowrap; }
.phase .progress { height: 6px; margin: 8px 0 10px; }
.task-list { list-style: none; display: flex; flex-direction: column; gap: 4px; }
.task-list li { display: flex; gap: 7px; align-items: flex-start; font-size: 12.5px; line-height: 1.75; }
.task-list .mark { flex: none; width: 16px; text-align: center; font-size: 11px; margin-top: 3px; }
li.done .mark { color: var(--green); }
li.done .task-text { color: #64748b; }
li.todo .mark { color: #94a3b8; }
.backlog { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.backlog-col { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
.backlog-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.backlog-head h3 { font-size: 14px; }
.backlog-col ul { list-style: none; display: flex; flex-direction: column; gap: 5px; }
.backlog-col li { font-size: 12.5px; display: flex; gap: 8px; align-items: flex-start; line-height: 1.7; }
.backlog-col li::before { content: "•"; color: var(--amber); flex: none; }
footer { margin-top: 34px; text-align: center; color: #8a97a6; font-size: 11.5px; }
@media (max-width: 980px) {
  .board { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .phases, .backlog { grid-template-columns: 1fr; }
}
@media (max-width: 560px) {
  .board { grid-template-columns: 1fr; }
  body { padding: 18px 10px 36px; }
}
"""


def render_page(board_text: str, roadmap_text: str, backlog_text: str = "") -> str:
    board = _parse_board(board_text)
    phases = _parse_phases(roadmap_text)
    backlog = _parse_backlog(backlog_text)

    total_done = sum(1 for p in phases for done, _ in p["tasks"] if done)
    total = sum(len(p["tasks"]) for p in phases)
    percent = round(100 * total_done / total) if total else 0
    progress_text = (
        f"{_fa_digits(total_done)} از {_fa_digits(total)} تسک · {_fa_digits(percent)}٪"
    )

    board_html = "".join(
        _render_column(name, board.get(name, [])) for name in COLUMN_ORDER
    )

    phase_html = []
    for phase in phases:
        tasks = phase["tasks"]
        done_count = sum(1 for done, _ in tasks if done)
        count = len(tasks)
        pct = round(100 * done_count / count) if count else 0
        items = "".join(_render_roadmap_task(done, raw) for done, raw in tasks)
        phase_html.append(
            '<div class="phase">'
            f'<div class="phase-head"><h3>{_esc(_phase_title_fa(phase))}</h3>'
            f'<span class="phase-stat">{_fa_digits(done_count)} از {_fa_digits(count)} · {_fa_digits(pct)}٪</span></div>'
            f'<div class="progress"><span style="width:{pct}%"></span></div>'
            f'<ul class="task-list">{items}</ul></div>'
        )

    backlog_html = []
    for name, items in backlog:
        label = BACKLOG_CATEGORIES_FA.get(name, name)
        list_items = "".join(
            f"<li>{_esc(BACKLOG_ITEMS_FA.get(item, item))}</li>" for item in items
        )
        backlog_html.append(
            '<div class="backlog-col">'
            f'<div class="backlog-head"><h3>{_esc(label)}</h3>'
            f'<span class="count">{_fa_digits(len(items))}</span></div>'
            f"<ul>{list_items}</ul></div>"
        )

    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>بهیاب · رودمپ</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%2316a34a'/%3E%3C/svg%3E">
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
<header>
  <div>
    <h1><span class="brand-dot"></span>رودمپ بهیاب</h1>
    <p class="sub">جست‌وجوی مفهومی روی داده‌های وب‌سایت شما، همیشه به‌روز — نمای زنده وضعیت پروژه</p>
  </div>
</header>

<div class="summary">
  <div class="summary-top"><strong>پیشرفت کل نقشه راه</strong><span>{progress_text}</span></div>
  <div class="progress"><span style="width:{percent}%"></span></div>
</div>

<h2>برد تسک‌ها</h2>
<div class="board">{board_html}</div>

<h2>فازها</h2>
<div class="phases">{"".join(phase_html)}</div>

<h2>بک‌لاگ</h2>
<div class="backlog">{"".join(backlog_html)}</div>

<footer>این صفحه به‌صورت خودکار از فایل‌های tasks/BOARD.md، tasks/ROADMAP.md و tasks/BACKLOG.md ساخته می‌شود و فقط خواندنی است.</footer>
</div>
</body>
</html>"""


def _read_task_file(name: str) -> str:
    path = _tasks_dir() / name
    return path.read_text(encoding="utf-8") if path.exists() else ""


def roadmap_page() -> HTMLResponse:
    return HTMLResponse(
        render_page(
            _read_task_file("BOARD.md"),
            _read_task_file("ROADMAP.md"),
            _read_task_file("BACKLOG.md"),
        )
    )
