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
    "v1.3 Kashi interface": "رابط کاربری کاشی نسخه ۱٫۳",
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
    "P11.1": "بازطراحی کامل رابط کاربری با سیستم طراحی کاشی",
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
            meta.append(
                f'تاریخ: <span class="ltr" style="font-family:inherit">{_fa_digits(part)}</span>'
            )
        elif part in ("main", "Doing", "Ready", "Review", "Blocked", "Done"):
            meta.append(f"شاخه: {_esc(part)}")
        elif part.startswith("Next step:"):
            continue
        elif re.match(r"^[A-Za-z0-9_./-]+$", part) and len(meta) == 0:
            meta.append(f"ایجنت: {_esc(part)}")
    id_html = f'<span class="tid">{_esc(task_id)}</span> ' if task_id else ""
    meta_html = f'<div class="m">{" · ".join(meta)}</div>' if meta else ""
    return f'<article class="kcard"><div class="t">{id_html}{_esc(title)}</div>{meta_html}</article>'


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


COLUMN_BADGES = {
    "Doing": "badge-doing",
    "Ready": "badge-info",
    "Review": "badge-wait",
    "Blocked": "badge-blocked",
    "Done": "badge-done",
}


def _render_column(name: str, items: list[str]) -> str:
    if name == "Done":
        cards = _render_done_chips(items)
    else:
        cards = "".join(_render_board_card(name, item) for item in items)
        if not cards:
            cards = '<p class="empty">—</p>'
    badge = COLUMN_BADGES.get(name, "badge-info")
    return (
        f'<section class="kcol kcol-{name.lower()}" aria-label="{_esc(COLUMN_LABELS[name])}">'
        f'<header class="kcol-head"><span class="badge {badge}">{_esc(COLUMN_LABELS[name])}</span>'
        f'<span class="count num">{_fa_digits(len(items))}</span></header>'
        f'<div class="kcol-body">{cards}</div></section>'
    )


def _phase_title_fa(phase: dict) -> str:
    name = PHASE_NAMES_FA.get(phase["name"], phase["name"])
    title = f"فاز {_fa_digits(phase['number'])} · {name}"
    if phase["hours"]:
        title += f" (~{_fa_digits(phase['hours'])} ساعت)"
    return title


def _phase_badge(done_count: int, count: int) -> str:
    if count and done_count == count:
        return '<span class="badge badge-done">تمام‌شده</span>'
    if done_count:
        return '<span class="badge badge-doing">در حال انجام</span>'
    return '<span class="badge badge-info">آماده</span>'


def _brand_svg() -> str:
    return (
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" aria-hidden="true">'
        '<path d="M 12 2 L 2 7 L 12 12 L 22 7 Z M 2 17 L 12 22 L 22 17 M 2 12 L 12 17 L 22 12"/></svg>'
    )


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
    column_counts = {name: len(board.get(name, [])) for name in COLUMN_ORDER}
    stats = [
        (f"{_fa_digits(percent)}٪", progress_text),
        (_fa_digits(column_counts["Doing"]), "در حال انجام"),
        (_fa_digits(column_counts["Ready"]), "آماده"),
        (_fa_digits(column_counts["Review"]), "در انتظار بررسی مالک"),
        (_fa_digits(column_counts["Blocked"]), "مسدود"),
        (_fa_digits(column_counts["Done"]), "انجام‌شده"),
    ]
    stats_html = "".join(
        f'<div class="stat"><span class="v num">{value}</span><span class="k">{label}</span></div>'
        for value, label in stats
    )

    phase_html = []
    for phase in phases:
        tasks = phase["tasks"]
        done_count = sum(1 for done, _ in tasks if done)
        count = len(tasks)
        pct = round(100 * done_count / count) if count else 0
        items = "".join(_render_roadmap_task(done, raw) for done, raw in tasks)
        fill_class = "fill fill-success" if count and done_count == count else "fill"
        phase_html.append(
            '<div class="card phase-card">'
            '<div class="card-head">'
            f"<h2>{_esc(_phase_title_fa(phase))}</h2>"
            f"{_phase_badge(done_count, count)}"
            "</div>"
            '<div class="card-body">'
            f'<div class="progress" role="progressbar" aria-valuenow="{pct}" aria-valuemin="0" aria-valuemax="100">'
            f'<div class="track"><div class="{fill_class}" style="width:{pct}%"></div></div>'
            f'<span class="label num">{_fa_digits(pct)}٪</span></div>'
            f'<p class="small" style="margin:var(--sp-2) 0">{_fa_digits(done_count)} از {_fa_digits(count)} · {_fa_digits(pct)}٪</p>'
            f'<ul class="task-list">{items}</ul>'
            "</div></div>"
        )

    backlog_html = []
    for name, items in backlog:
        label = BACKLOG_CATEGORIES_FA.get(name, name)
        list_items = "".join(
            f"<li>{_esc(BACKLOG_ITEMS_FA.get(item, item))}</li>" for item in items
        )
        backlog_html.append(
            '<div class="card">'
            '<div class="card-head">'
            f"<h2>{_esc(label)}</h2>"
            f'<span class="badge num">{_fa_digits(len(items))}</span>'
            "</div>"
            f'<div class="card-body"><ul class="backlog-list">{list_items}</ul></div></div>'
        )

    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>بهیاب · رودمپ</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%230F62FE'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/static/tokens.css">
<link rel="stylesheet" href="/static/kashi/kashi.css">
<link rel="stylesheet" href="/static/brand.css">
<link rel="stylesheet" href="/static/shared.css">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/theme.js"></script>
</head>
<body>
<header class="topbar">
  <a class="brand" href="/roadmap">{_brand_svg()}بهیاب</a>
  <nav>
    <a href="/roadmap" aria-current="page">نقشه‌راه</a>
    <a href="/demo">دمو</a>
    <a href="/dashboard">میزکار</a>
  </nav>
  <span class="spacer"></span>
  <span class="muted" style="font-size:var(--fs-caption)">به‌روزرسانی خودکار از <span class="ltr">tasks/BOARD.md</span></span>
  <button type="button" class="btn btn-ghost btn-sm theme-toggle" data-toggle-theme aria-label="تغییر پوسته">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" aria-hidden="true"><path d="M 20 13.5 C 16 14.5 11.5 11.5 11.5 6.5 C 11.5 5.3 11.8 4.1 12.3 3 C 7 4.4 4 8.8 4 13 C 4 18 8 22 13 22 C 17.5 22 21.2 18.5 21.9 14.3 C 21.3 13.9 20.7 13.6 20 13.5 Z"/></svg>
    <span>پوسته</span>
  </button>
</header>
<main class="page roadmap">
<div class="container">
  <div class="page-head">
    <h1>نقشه‌راه بهیاب</h1>
    <span class="sub">رودمپ بهیاب · جست‌وجوی مفهومی روی داده‌های وب‌سایت شما، همیشه به‌روز</span>
  </div>

  <div class="card card-pad" style="margin-bottom:var(--sp-6)">
    <div class="row" style="flex-wrap:wrap; gap:var(--sp-5)">{stats_html}</div>
    <hr class="sep">
    <div class="progress" role="progressbar" aria-valuenow="{percent}" aria-valuemin="0" aria-valuemax="100">
      <div class="track"><div class="fill fill-success" style="width:{percent}%"></div></div>
      <span class="label num">{progress_text}</span>
    </div>
  </div>

  <h2 style="margin-bottom:var(--sp-3)">وضعیت کارها</h2>
  <div class="kanban" style="margin-bottom:var(--sp-8);grid-auto-columns:minmax(200px,1fr)">{board_html}</div>

  <h2 style="margin-bottom:var(--sp-3)">فازها</h2>
  <div class="grid phases-grid" style="margin-bottom:var(--sp-8)">{"".join(phase_html)}</div>

  <h2 style="margin-bottom:var(--sp-3)">بک-لاگ</h2>
  <div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(280px,1fr))">{"".join(backlog_html)}</div>

  <footer class="roadmap-footer">این صفحه به‌صورت خودکار از فایل‌های <span class="ltr">tasks/BOARD.md</span>، <span class="ltr">tasks/ROADMAP.md</span> و <span class="ltr">tasks/BACKLOG.md</span> ساخته می‌شود و فقط خواندنی است.</footer>
</div>
</main>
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
