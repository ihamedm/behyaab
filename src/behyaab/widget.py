"""Public RTL search and chat widget embeddable with one line or an iframe (P6.5).

shortcut: any domain may frame the widget with a valid search key; add a
per-workspace allowed-domain list in the P8.4 security pass.
"""

from __future__ import annotations

import html
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import HTMLResponse

from behyaab.db import get_db

router = APIRouter(tags=["widget"], include_in_schema=False)

WIDGET_LOADER_JS = r"""(function () {
  var script = document.currentScript;
  if (!script) return;
  var collectionId = script.getAttribute("data-collection-id");
  if (!collectionId) return;
  var apiKey = script.getAttribute("data-api-key") || "";
  var base = new URL(script.src, window.location.href).origin;
  var wrapper = document.createElement("div");
  wrapper.setAttribute("data-behyaab-widget", collectionId);
  var frame = document.createElement("iframe");
  frame.src =
    base +
    "/widget/" +
    encodeURIComponent(collectionId) +
    "#key=" +
    encodeURIComponent(apiKey);
  frame.title = "جست‌وجو و پرسش بهیاب";
  frame.lang = "fa";
  frame.style.width = "100%";
  frame.style.maxWidth = "720px";
  frame.style.height = "640px";
  frame.style.border = "0";
  frame.style.borderRadius = "16px";
  frame.style.boxShadow = "0 8px 30px rgba(15, 23, 42, 0.12)";
  wrapper.appendChild(frame);
  var insert = function () {
    if (script.parentNode) script.parentNode.insertBefore(wrapper, script.nextSibling);
    else document.body.appendChild(wrapper);
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", insert);
  } else {
    insert();
  }
})();
"""

_WIDGET_CSS = """
:root { color-scheme: light; --bg:#f3f5f8; --card:#fff; --line:#dde2e8; --text:#1b2430;
  --muted:#687586; --green:#16a34a; --green-dark:#15803d; --blue:#2563eb; --soft:#eef2f7; }
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { min-height: 100%; }
body { font-family: "Vazirmatn", "IRANSans", "Segoe UI", Tahoma, sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.8; padding: 12px; }
.widget { max-width: 700px; margin: 0 auto; }
.head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px;
  margin-bottom: 10px; }
h1 { font-size: 17px; font-weight: 800; }
.sub { color: var(--muted); font-size: 12px; }
.powered { color: var(--muted); font-size: 11px; white-space: nowrap; padding-top: 3px; }
.panel { background: var(--card); border: 1px solid var(--line); border-radius: 14px;
  padding: 12px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }
.tabs { display: flex; gap: 6px; margin-bottom: 10px; }
.tab { border: 1px solid var(--line); background: var(--card); color: var(--text);
  border-radius: 9px; padding: 5px 14px; font: inherit; font-size: 13px; cursor: pointer; }
.tab[aria-pressed="true"] { background: var(--soft); border-color: #b9c4d2; font-weight: 700; }
form { display: flex; gap: 8px; }
input[type="search"] { flex: 1; min-width: 0; border: 1px solid var(--line); border-radius: 9px;
  padding: 9px 11px; font: inherit; font-size: 14px; background: #fff; }
input[type="search"]:focus { outline: 2px solid #bfdbfe; border-color: var(--blue); }
button.primary { border: 0; border-radius: 9px; background: var(--green); color: #fff;
  padding: 0 18px; font: inherit; font-size: 13px; font-weight: 700; cursor: pointer;
  white-space: nowrap; }
button.primary:hover { background: var(--green-dark); }
button.primary:disabled { opacity: .55; cursor: default; }
.bar { display: flex; justify-content: space-between; align-items: center; gap: 8px;
  margin: 8px 2px 0; min-height: 20px; }
.link { border: 0; background: none; color: var(--blue); font: inherit; font-size: 12px;
  cursor: pointer; }
.status { color: var(--muted); font-size: 12px; }
.error { color: #b91c1c; font-size: 12px; background: #fef2f2; border: 1px solid #fecaca;
  border-radius: 9px; padding: 7px 10px; margin-top: 10px; }
.hidden { display: none !important; }
.results { margin-top: 10px; display: grid; gap: 8px; }
.empty { color: var(--muted); font-size: 13px; padding: 8px 2px; }
.result { border: 1px solid var(--line); border-radius: 11px; padding: 9px 11px; background: #fff; }
.rhead { display: flex; gap: 8px; align-items: baseline; margin-bottom: 4px; flex-wrap: wrap; }
.rank { color: var(--muted); font-size: 12px; }
.ext { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px;
  direction: ltr; unicode-bidi: isolate; color: #334155; }
.fields { display: grid; gap: 2px; }
.field { display: flex; gap: 6px; flex-wrap: wrap; font-size: 13px; }
.fkey { color: var(--muted); font-size: 12px; }
.fval { unicode-bidi: isolate; }
.answer { border: 1px solid var(--line); border-radius: 11px; padding: 11px 12px;
  background: #fff; margin-top: 10px; }
.badge { display: inline-block; border-radius: 999px; padding: 1px 9px; font-size: 11.5px;
  background: var(--soft); color: #334155; margin-bottom: 5px; }
.meta { color: var(--muted); font-size: 11.5px; margin-bottom: 5px; }
.answer-text { white-space: pre-wrap; font-size: 13.5px; line-height: 1.9; }
.sources { margin-top: 8px; display: grid; gap: 6px; }
.source { background: #f8fafc; border: 1px solid var(--line); border-radius: 9px;
  padding: 6px 9px; font-size: 12px; }
.source-head { display: flex; gap: 6px; align-items: baseline; margin-bottom: 2px; }
@media (max-width: 520px) { form { flex-direction: column; } button.primary { padding: 9px; } }
"""

_WIDGET_PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>بهیاب · جست‌وجو و پرسش</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='%2316a34a'/%3E%3C/svg%3E">
<style>__CSS__</style>
</head>
<body>
<div class="widget" id="widget" data-collection-id="__COLLECTION_ID__">
  <div class="head">
    <div>
      <h1>__COLLECTION_NAME__</h1>
      <p class="sub">جست‌وجو و پرسش استناددار در داده‌های این مجموعه</p>
    </div>
    <span class="powered">بهیاب</span>
  </div>
  <section class="panel" aria-label="فرم جست‌وجو و پرسش">
    <div class="tabs" role="group" aria-label="حالت">
      <button type="button" class="tab" id="tab-search" aria-pressed="true">جست‌وجو</button>
      <button type="button" class="tab" id="tab-chat" aria-pressed="false">پرسش</button>
    </div>
    <form id="form" autocomplete="off">
      <input type="search" id="query" name="query" maxlength="2000" required
        placeholder="مثلاً رگولاتور پنج ولت" aria-label="پرسش">
      <button type="submit" class="primary" id="submit">جست‌وجو</button>
    </form>
    <div class="bar">
      <span class="status" id="status" role="status" aria-live="polite"></span>
      <button type="button" class="link hidden" id="new-chat">گفت‌وگوی جدید</button>
    </div>
    <div class="error hidden" id="error" role="alert"></div>
    <div class="results hidden" id="search-results"></div>
    <div class="hidden" id="chat-results"></div>
  </section>
</div>
<script>
(function () {
  var root = document.getElementById("widget");
  var collectionId = root.getAttribute("data-collection-id");
  var apiKey = "";
  try {
    apiKey = new URLSearchParams(window.location.hash.slice(1)).get("key") || "";
  } catch (e) {
    apiKey = "";
  }
  var form = document.getElementById("form");
  var input = document.getElementById("query");
  var submit = document.getElementById("submit");
  var statusEl = document.getElementById("status");
  var errorEl = document.getElementById("error");
  var searchBox = document.getElementById("search-results");
  var chatBox = document.getElementById("chat-results");
  var tabSearch = document.getElementById("tab-search");
  var tabChat = document.getElementById("tab-chat");
  var newChat = document.getElementById("new-chat");
  var mode = "search";
  var conversationId = null;
  var busy = false;

  function toFa(value) {
    return String(value).replace(/[0-9]/g, function (digit) {
      return "۰۱۲۳۴۵۶۷۸۹"[Number(digit)];
    });
  }
  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function showError(message) {
    errorEl.textContent = message || "";
    errorEl.classList.toggle("hidden", !message);
  }
  function renderFields(fields) {
    var wrap = el("div", "fields");
    var entries = Object.entries(fields || {});
    entries.forEach(function (entry) {
      var row = el("div", "field");
      row.dir = "auto";
      row.appendChild(el("span", "fkey", entry[0]));
      var value = entry[1];
      var text = value !== null && typeof value === "object"
        ? JSON.stringify(value)
        : String(value);
      row.appendChild(el("span", "fval", text));
      wrap.appendChild(row);
    });
    return wrap;
  }
  function setMode(next) {
    mode = next;
    tabSearch.setAttribute("aria-pressed", next === "search" ? "true" : "false");
    tabChat.setAttribute("aria-pressed", next === "chat" ? "true" : "false");
    submit.textContent = next === "search" ? "جست‌وجو" : "پرسش";
    input.placeholder = next === "search" ? "مثلاً رگولاتور پنج ولت" : "پرسش خود را بنویسید";
    searchBox.classList.toggle("hidden", next !== "search" || !searchBox.childNodes.length);
    chatBox.classList.toggle("hidden", next !== "chat" || !chatBox.childNodes.length);
    newChat.classList.toggle("hidden", next !== "chat" || !conversationId);
    statusEl.textContent = "";
    showError("");
  }
  function renderSearch(items) {
    searchBox.textContent = "";
    searchBox.classList.remove("hidden");
    if (!items.length) {
      searchBox.appendChild(el("p", "empty", "نتیجه‌ای پیدا نشد."));
      return;
    }
    statusEl.textContent = toFa(items.length) + " نتیجه";
    items.forEach(function (item, index) {
      var card = el("article", "result");
      var head = el("div", "rhead");
      head.appendChild(el("span", "rank", "[" + toFa(index + 1) + "]"));
      head.appendChild(el("span", "ext", item.external_id));
      card.appendChild(head);
      card.appendChild(renderFields(item.fields));
      searchBox.appendChild(card);
    });
  }
  function statusLabel(status) {
    if (status === "ok") return "پاسخ استناددار";
    if (status === "i_dont_know") return "پاسخی پیدا نشد";
    if (status === "results_only") return "فقط نتایج";
    return status || "پاسخ";
  }
  function renderAnswer(data) {
    chatBox.textContent = "";
    chatBox.classList.remove("hidden");
    var box = el("div", "answer");
    box.appendChild(el("span", "badge", statusLabel(data.status)));
    var meta = "تولیدکننده: " + (data.provider || "—");
    if (data.rewritten_query) meta += " · پرسش بازنویسی‌شده: " + data.rewritten_query;
    box.appendChild(el("p", "meta", meta));
    box.appendChild(el("div", "answer-text", data.answer || ""));
    chatBox.appendChild(box);
    var cited = {};
    (data.citations || []).forEach(function (citation) { cited[citation.id] = true; });
    var sources = data.sources || [];
    if (sources.length) {
      var list = el("div", "sources");
      sources.forEach(function (source) {
        var row = el("div", "source");
        var head = el("div", "source-head");
        head.appendChild(el("span", "rank", "[" + toFa(source.index) + "]"));
        head.appendChild(el("span", "ext", source.external_id));
        if (cited[source.id]) head.appendChild(el("span", "rank", "✓ استناد"));
        row.appendChild(head);
        row.appendChild(renderFields(source.fields));
        list.appendChild(row);
      });
      chatBox.appendChild(list);
    }
  }
  async function errorMessage(response) {
    if (response.status === 401 || response.status === 403) {
      return "کلید دسترسی ویجت نامعتبر است.";
    }
    if (response.status === 404) return "کالکشن یا گفت‌وگوی انتخاب‌شده پیدا نشد.";
    if (response.status === 429) return "سقف مصرف این فضای کاری پر شده است.";
    if (response.status === 422) return "پرسش یا درخواست نامعتبر است.";
    try {
      var body = await response.json();
      if (body && typeof body.detail === "string") return body.detail;
    } catch (e) {}
    return "خطا در ارتباط با سرور.";
  }
  async function run(query) {
    if (busy || !query) return;
    if (!apiKey) {
      showError("کلید دسترسی ویجت تنظیم نشده است.");
      return;
    }
    busy = true;
    submit.disabled = true;
    showError("");
    statusEl.textContent = mode === "search" ? "در حال جست‌وجو…" : "در حال تولید پاسخ…";
    try {
      var endpoint = mode === "search" ? "/search" : "/answer";
      var payload = mode === "search"
        ? { query: query, limit: 5, mode: "hybrid" }
        : { query: query, stream: false };
      if (mode === "chat" && conversationId) payload.conversation_id = conversationId;
      var response = await fetch(
        "/collections/" + encodeURIComponent(collectionId) + endpoint,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-API-Key": apiKey },
          body: JSON.stringify(payload)
        }
      );
      if (!response.ok) {
        var message = await errorMessage(response);
        statusEl.textContent = "";
        showError(message);
        return;
      }
      var data = await response.json();
      if (mode === "search") {
        renderSearch(data);
        input.value = "";
      } else {
        if (data.conversation_id) conversationId = data.conversation_id;
        renderAnswer(data);
        newChat.classList.remove("hidden");
        statusEl.textContent = "";
        input.value = "";
      }
    } catch (err) {
      console.error(err);
      statusEl.textContent = "";
      showError("خطا در ارتباط با سرور.");
    } finally {
      busy = false;
      submit.disabled = false;
    }
  }
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    run(input.value.trim());
  });
  tabSearch.addEventListener("click", function () { setMode("search"); });
  tabChat.addEventListener("click", function () { setMode("chat"); });
  newChat.addEventListener("click", function () {
    conversationId = null;
    chatBox.textContent = "";
    chatBox.classList.add("hidden");
    newChat.classList.add("hidden");
    statusEl.textContent = "";
    showError("");
  });
  if (!apiKey) showError("کلید دسترسی ویجت تنظیم نشده است.");
})();
</script>
</body>
</html>"""


def render_widget_page(collection_id: UUID, collection_name: str) -> str:
    return (
        _WIDGET_PAGE.replace("__CSS__", _WIDGET_CSS)
        .replace("__COLLECTION_ID__", str(collection_id))
        .replace("__COLLECTION_NAME__", html.escape(collection_name, quote=True))
    )


@router.get("/widget/{collection_id}", response_class=HTMLResponse)
def widget_page(
    collection_id: UUID,
    conn: Annotated[psycopg.Connection, Depends(get_db)],
) -> HTMLResponse:
    row = conn.execute(
        "SELECT name FROM collections WHERE id = %s", (collection_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="collection not found")
    return HTMLResponse(
        render_widget_page(collection_id, row[0]),
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "frame-ancestors *",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/widget.js")
def widget_loader() -> Response:
    return Response(
        content=WIDGET_LOADER_JS,
        media_type="application/javascript",
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )
