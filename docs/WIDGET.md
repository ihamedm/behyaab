# Behyaab widget

The public widget embeds Persian RTL search and cited chat on any website,
with an English LTR option (P6.7). It is a small server-rendered iframe page
(`GET /widget/{collection_id}`) plus a one-line loader script
(`GET /widget.js`); there is no frontend build step.

## 1. Create a search-only API key

Create a workspace key with only the `search` scope (see `docs/API.md`):

```bash
curl -sS -X POST "http://localhost:8000/workspaces/$WORKSPACE_ID/api-keys" \
  -H "Content-Type: application/json" \
  -d '{"name": "website-widget", "scopes": ["search"]}'
```

Use the returned `token` (`bhk_...`) as `data-api-key`. Never use a key with
the `restricted` scope in a public widget: restricted fields (for example
purchase price) are filtered by the server for search-only keys and never
reach the browser or a model.

## 2. One-line install

Paste this where the widget should appear:

```html
<script src="http://localhost:8000/widget.js" data-collection-id="COLLECTION_ID" data-api-key="bhk_..." async></script>
```

Add `data-lang="en"` for the English LTR widget (default is `fa`). The loader
inserts the iframe at the script location. The API key is passed
in the iframe URL fragment (`#key=...`), so it is not sent to the server when
the widget page loads; the widget script reads it in the browser and sends it
in the `X-API-Key` header on same-origin API calls.

## Direct iframe

If you prefer to place the iframe yourself:

```html
<iframe src="http://localhost:8000/widget/COLLECTION_ID#key=bhk_..." title="جست‌وجو و پرسش بهیاب" lang="fa" style="width:100%;max-width:720px;height:640px;border:0;border-radius:16px" loading="lazy"></iframe>
```

For English use `http://localhost:8000/widget/COLLECTION_ID?lang=en#key=bhk_...`,
`title="Behyaab search and ask"` and `lang="en"`. The language link inside the
widget preserves the `#key=` fragment; the widget also honors the
`behyaab_lang` cookie when `?lang=` is omitted.

## What it does

- **جست‌وجو (search):** calls `POST /collections/{id}/search` with hybrid
  search, top 5, and renders the returned fields. Restricted fields are never
  returned for a search-only key.
- **پرسش (chat):** calls `POST /collections/{id}/answer` with the workspace's
  configured provider chain (non-streaming) and renders the cited answer,
  provider, rewritten follow-up query, sources and citation marks. The widget
  keeps the returned `conversation_id` for follow-up questions and offers
  «گفت‌وگوی جدید» to start a fresh conversation. Spend limits, fallback to
  results-only, and "I don't know" responses are handled and shown in the
  selected language. In the English UI the tab is **Ask**, the chat composer
  and status labels use English, and Persian digits are replaced with Latin
  digits.
- All user/data text is inserted with `textContent`, not HTML, so item fields
  and collection names cannot inject markup.
- The widget page sends `Content-Security-Policy: frame-ancestors *` and
  `Referrer-Policy: no-referrer`, and requires no cookies or login.

## Limitations

- The public key is visible in the embedding page; protect it with the
  `search` scope only and rotate/revoke it from the API if abused.
- There is no per-workspace allowed-domain list yet; a search key works from
  any embedding site. Domain allowlisting belongs to the security pass in P8.4.
- Chat is non-streaming in the widget; streaming remains available through the
  API (`stream: true`).

## نصب سریع (فارسی)

۱. یک کلید API فقط با دسترسی `search` بسازید (نه `restricted`).
۲. خط زیر را در صفحهٔ سایت خود قرار دهید:

```html
<script src="http://localhost:8000/widget.js" data-collection-id="شناسه-کالکشن" data-api-key="bhk_..." async></script>
```

۳. یا مستقیم با iframe جاسازی کنید:

```html
<iframe src="http://localhost:8000/widget/شناسه-کالکشن#key=bhk_..." title="جست‌وجو و پرسش بهیاب" lang="fa" style="width:100%;max-width:720px;height:640px;border:0;border-radius:16px" loading="lazy"></iframe>
```

ویجت راست‌به‌چپ است و دو حالت «جست‌وجو» و «پرسش» دارد. پرسش‌ها با زنجیرهٔ
ارائه‌دهندگان همین فضای کاری پاسخ داده می‌شوند و منابع و شمارهٔ ارجاع نمایش
داده می‌شود. فیلدهای محرمانه برای کلید `search` هرگز به مرورگر یا مدل نمی‌رسند.
