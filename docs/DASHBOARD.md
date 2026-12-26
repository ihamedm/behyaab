# Dashboard login and roles (P6.1)

The server-rendered dashboard lives at `/dashboard`. It uses its own email and
password accounts, separate from API keys; one account belongs to one workspace
and holds one workspace role.

## Pages

- `GET /login` — Persian RTL login form; redirects to `/dashboard` when a valid
  session exists.
- `POST /login` — verifies the password and sets the `behyaab_session` cookie
  (`HttpOnly`, `SameSite=Lax`, seven-day lifetime, `Secure` when
  `BEHYAAB_SESSION_COOKIE_SECURE=true`). `next` is accepted only as a local
  path.
- `POST /logout` — revokes the session row and clears the cookie.
- `GET /dashboard` — requires a valid session and the `view_dashboard`
  permission; shows the workspace, account, role and permissions.
- `GET /dashboard/users` — requires `manage_users` (owner by default) and lists
  active users in the workspace.

Unauthenticated page requests redirect to `/login`; a logged-in user without a
permission gets HTTP `403`.

## Roles and permissions

Roles are rows in the existing `roles` table per workspace. Default roles are
created lazily when a user with that role is first added:

| Role | Persian label | Permissions |
| --- | --- | --- |
| `owner` | مالک | `manage_workspace`, `manage_users`, `manage_collections`, `manage_providers`, `view_collections`, `view_usage`, `view_dashboard` |
| `admin` | مدیر | `manage_collections`, `manage_providers`, `view_collections`, `view_usage`, `view_dashboard` |
| `viewer` | بیننده | `view_collections`, `view_usage`, `view_dashboard` |

## Security

- Passwords are hashed with scrypt (`n=2^14`, `r=8`, `p=1`, random 16-byte
  salt); minimum length is 8 characters. Passwords and hashes are never logged
  or rendered.
- Session tokens are random and only their SHA-256 hash is stored in
  `dashboard_sessions`; expired, revoked or deactivated-user sessions fail
  closed. Successful logins, failures and revocations are logged to
  `behyaab.auth` without secrets.
- Login responses and authenticated pages send `Cache-Control: no-store`.
- Set `BEHYAAB_SESSION_COOKIE_SECURE=true` when serving over HTTPS.

## Creating the first user

There is no public signup. Create accounts from the server or container:

```bash
python -m behyaab.auth create-user \
  --workspace-id "$WORKSPACE_ID" \
  --email owner@example.com \
  --role owner \
  --name "Owner"
```

Omit `--password` to be prompted securely, or pass it for scripted local setup.
Run inside Docker with:

```bash
docker compose exec api python -m behyaab.auth create-user ...
```

Migrations add `dashboard_users` and `dashboard_sessions`
(`migrations/0005_dashboard_auth.sql`).
