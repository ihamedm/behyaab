# Operations: backup, restore and upgrade

This guide covers running Behyaab with Docker Compose (`compose.yaml`), backing
up and restoring all persistent state, and upgrading between releases. Write
down your workspace IDs and keep `.env` in a password manager or secret store:
the database backup and `BEHYAAB_PROVIDER_ENCRYPTION_KEY` are both needed for a
complete recovery.

## What to back up

| Item | Where it lives | Needed for restore? |
|---|---|---|
| PostgreSQL database | named volume `pgdata` (service `postgres`) | Yes: workspaces, collections, items, chunks/vectors, jobs, users, sessions, API keys (hashed), conversations, usage, analytics, workspace provider settings (encrypted keys) |
| `.env` / environment | untracked `.env` or your secret store | Yes: `BEHYAAB_PROVIDER_ENCRYPTION_KEY` must be the same value or stored provider API keys cannot be decrypted; also keep any `BEHYAAB_*` overrides |
| Uploaded local files | `local-data/` (not mounted into Compose by default) | Only if you use them as an import source; keep your own copy |
| Model cache | named volume `model_cache` | No: re-downloaded on first use; back up only for offline installs |

A database dump contains sensitive data (customer records, password and API
key hashes, encrypted provider keys and analytics). Store backups encrypted and
access-controlled, and never commit them to git. `backups/` is gitignored.

## Back up the database

Use `pg_dump` while the stack is running: it creates a consistent snapshot
without stopping the API or worker. Keep at least one copy off the host.

```bash
mkdir -p backups
docker compose exec -T postgres pg_dump -U behyaab -d behyaab -Fc \
  > "backups/behyaab-$(date +%Y%m%d-%H%M%S).dump"
```

Example daily cron entry (UTC, keeps 14 days):

```cron
0 2 * * * cd /opt/behyaab && docker compose exec -T postgres pg_dump -U behyaab -d behyaab -Fc > "backups/behyaab-$(date +\%Y\%m\%d).dump" && find backups -name 'behyaab-*.dump' -mtime +14 -delete
```

Do not copy the live `pgdata` volume files while PostgreSQL is running; those
files can be inconsistent. If you prefer a volume snapshot, stop `api`, `worker`
and `postgres` first, then archive the volume with the stack stopped.

## Restore

1. Stop writers so nothing changes the database during restore:

   ```bash
   docker compose stop api worker
   ```

2. Make sure `.env` contains the original `BEHYAAB_PROVIDER_ENCRYPTION_KEY`
   (and any other required settings).

3. Restore into a clean database. This replaces all current data:

   ```bash
   docker compose exec -T postgres dropdb -U behyaab --if-exists --force behyaab
   docker compose exec -T postgres createdb -U behyaab behyaab
   docker compose exec -T postgres pg_restore -U behyaab -d behyaab \
     --no-owner --no-privileges < backups/behyaab-YYYYMMDD-HHMMSS.dump
   ```

4. Start the services again. The worker (and API) applies any pending
   migrations on startup:

   ```bash
   docker compose up -d api worker
   ```

5. Verify:

   ```bash
   curl -fsS http://localhost:8000/health
   docker compose exec -T postgres psql -U behyaab -d behyaab \
     -c "SELECT version FROM schema_migrations ORDER BY version;"
   docker compose logs --tail=100 api worker
   ```

   Then open `/roadmap`, sign in to `/dashboard`, run a search with an existing
   key, and check that indexing jobs are `done`. New API keys are not required;
   previously issued keys continue to work.

### Test a backup without touching production

Practice restores and validate backups in a scratch database, then drop it:

```bash
docker compose exec -T postgres createdb -U behyaab behyaab_restore_check
docker compose exec -T postgres pg_restore -U behyaab -d behyaab_restore_check \
  --no-owner --no-privileges < backups/behyaab-YYYYMMDD-HHMMSS.dump
docker compose exec -T postgres psql -U behyaab -d behyaab_restore_check \
  -c "SELECT count(*) AS workspaces FROM workspaces;"
docker compose exec -T postgres psql -U behyaab -d behyaab_restore_check \
  -c "SELECT version FROM schema_migrations ORDER BY version;"
docker compose exec -T postgres dropdb -U behyaab behyaab_restore_check
```

If the restore fails because of a changed `BEHYAAB_PROVIDER_ENCRYPTION_KEY`,
restore the old key rather than re-entering every provider secret; otherwise
re-enter the provider API keys in `/dashboard/providers`.

## Upgrade

Behyaab upgrades in place with Docker Compose. Migrations are additive SQL
files in `migrations/`, applied automatically on startup by `python -m
behyaab.db migrate` (run by the API container and the worker). They are
forward-only, so always take a backup before upgrading and keep the previous
checkout/image until verification passes.

1. **Back up first.** Run `pg_dump` as above and save `.env` / the encryption
   key. Note the current revision (`git describe --tags --always` or your
   deployed tag).

2. **Get the new code.** Pull or check out the release tag:

   ```bash
   git fetch --tags
   git checkout v1.0.0   # or the release tag you are deploying
   git diff --stat OLD..NEW -- compose.yaml Dockerfile .env.example
   ```

   Review any new environment variables or Compose changes before starting.
   Never commit `.env`.

3. **Rebuild and restart:**

   ```bash
   docker compose build
   docker compose up -d
   docker compose logs -f api worker
   ```

   The first start downloads the embedding model if the `model_cache` volume
   is empty; the cache persists across upgrades. Wait for the `api` health check
   to become healthy and for the log line showing the API started.

4. **Verify after upgrade:**

   ```bash
   curl -fsS http://localhost:8000/health
   docker compose exec -T postgres psql -U behyaab -d behyaab \
     -c "SELECT version FROM schema_migrations ORDER BY version;"
   curl -fsS http://localhost:8000/roadmap > /dev/null
   ```

   Check the dashboard, a search request, and the worker job list. The API
   validates its key scopes on startup of a request; existing `search` and
   `restricted` keys keep working across upgrades.

5. **Upgrading to v1.0 / P8.4 key scopes:** item writes and job lookups now
   require a key with the `write` scope, and API-key issue/revoke requires an
   `admin` key. Existing `search`/`restricted` keys are unaffected. Create
   any missing keys from inside the API container if you have no admin key
   yet:

   ```bash
   docker compose exec api python -m behyaab.api_keys create-key \
     --workspace-id "$WORKSPACE_ID" \
     --name ops-write \
     --scopes write,search
   ```

   Store the printed token once; it is not shown again. See `docs/API.md` for
   scope details and `docs/WIDGET.md` for widget domain allowlisting.

6. **Rollback if verification fails:** stop the stack, restore the pre-upgrade
   dump (see Restore), check out the previous tag, and run `docker compose up
   -d --build`. Do not downgrade the schema without restoring the matching
   backup; migrations are not reversed automatically.

## Security operations checklist

- **API keys:** only SHA-256 hashes are stored; plaintext tokens are shown once.
  Use `search` on public widgets, keep `restricted`, `write` and `admin` keys
  server-side, and rotate by issuing a new key and revoking the old one through
  `DELETE /workspaces/{workspace_id}/api-keys/{key_id}` with an `admin` key (or
  the CLI for bootstrap). Logs never include token values.
- **Rate limits:** `BEHYAAB_RATE_LIMIT_PER_MINUTE` (default `600`, `0` disables)
  caps requests per key with HTTP `429` and `Retry-After`. The limiter is
  in-process per API container (shortcut: use a shared proxy/store before
  running multiple API replicas behind a load balancer).
- **Spend limits:** `BEHYAAB_DAILY_SPEND_LIMIT_USD` and
  `BEHYAAB_MONTHLY_SPEND_LIMIT_USD` are checked before every generated answer.
- **Widget domains:** set a workspace allowlist on `/dashboard` (owner only);
  the widget page then sends `Content-Security-Policy: frame-ancestors 'self'
  <allowed domains>`. An empty list preserves the permissive default. Domain
  allowlisting is browser frame protection, not a replacement for rotating a
  leaked public `search` key.
- **Secrets:** keep `.env` out of git (CI runs gitleaks), keep
  `BEHYAAB_PROVIDER_ENCRYPTION_KEY` stable, and set
  `BEHYAAB_SESSION_COOKIE_SECURE=true` behind HTTPS.
- **SSRF:** crawler URLs and redirects are validated to public addresses before
  each fetch (see `docs/DASHBOARD.md` and `tests/test_crawler.py`). The HTTP
  workflow node (Phase 9) must apply the same allowlist/validation rules.
- **Backups:** store them encrypted, restrict access, test restore quarterly,
  and delete old dumps according to your retention policy.
