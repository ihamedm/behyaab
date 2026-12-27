# Behyaab widget

The public widget embeds Persian RTL search and cited chat on any website,
with an English LTR option (P6.7). It is a small server-rendered iframe page
(`GET /widget/{collection_id}`) plus a one-line loader script
(`GET /widget.js`); there is no frontend build step.

## 1. Create a search-only API key

Create a workspace key with only the `search` scope. Key management requires
an `admin` key, so bootstrap from inside the API container (or use the admin
API in `docs/API.md`):

```bash
docker compose exec api python -m behyaab.api_keys create-key \
  --workspace-id "$WORKSPACE_ID" \
  --name website-widget \
  --scopes search
```

With an existing admin key, the HTTP equivalent is:

```bash
curl -sS -X POST "http://localhost:8000/workspaces/$WORKSPACE_ID/api-keys" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $BEHYAAB_ADMIN_KEY" \
  -d '{"name": "website-widget", "scopes": ["search"]}'
```

Use the returned `token` (`bhk_...`) as `data-api-key`. Never use a key with
the `restricted` scope in a public widget: restricted fields (for example
purchase price) are filtered by the server for search-only keys and never
reach the browser or a model.

## 2. Limit allowed embedding domains (recommended)

Sign in to `/dashboard` as a workspace owner and fill in **Widget allowed
domains / دامنه‌های مجاز ویجت** (`POST /dashboard/widget-domains`). Enter a
comma-separated list of hosts that may frame the widget, for example:

```text
https://shop.example.com, *.example.com
```

When the list is non-empty the widget page sends
`Content-Security-Policy: frame-ancestors 'self' <domains>`, so browsers block
other sites from embedding it. An empty list keeps the permissive
`frame-ancestors *` default for local development. Changes are saved in the
workspace and apply immediately; invalid entries or more than 50 domains are
rejected.

This is browser frame protection; the public `search` key is still visible in
the embedding page, so keep it scoped to `search` only and rotate it if abused.

## 3. One-line install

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
- The widget page sends a `Content-Security-Policy` with `frame-ancestors`
  (restricted to the workspace's allowed domains when configured), plus
  `Referrer-Policy: no-referrer` and `X-Content-Type-Options: nosniff`, and
  requires no cookies or login.

## Limitations

- The public key is visible in the embedding page; protect it with the
  `search` scope only and rotate/revoke it from the API if abused.
- Domain allowlisting is enforced by browser `frame-ancestors`; it prevents
  framing by other sites but does not stop direct API calls if a key leaks.
- Chat is non-streaming in the widget; streaming remains available through the
  API (`stream: true`).

## نصب سریع (فارسی)

۱. یک کلید API فقط با دسترسی `search` بسازید (نه `restricted`):

```bash
docker compose exec api python -m behyaab.api_keys create-key \
  --workspace-id "$WORKSPACE_ID" --name website-widget --scopes search
```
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
برای محدود کردن دامنه‌های مجاز جاسازی، به‌عنوان مالک فضای کاری در `/dashboard`
فهرست «دامنه‌های مجاز ویجت» را ذخیره کنید؛ هدر `frame-ancestors` ویجت
بر اساس همین فهرست تنظیم می‌شود.
