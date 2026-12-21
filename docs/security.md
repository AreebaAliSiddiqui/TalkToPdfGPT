# Security

This page describes how accounts, data and provider credentials are protected, and what operators must configure.

## Accounts and sessions

- Passwords are hashed with Werkzeug's `generate_password_hash`.
- Browser sessions use an HTTP-only, `SameSite=Lax` cookie. Set `SESSION_COOKIE_SECURE=true` behind HTTPS.
- API tokens are signed and expiring (`AUTH_TOKEN_MAX_AGE_SECONDS`) and are revoked on logout.
- With `AUTH_ENABLED=true` the app refuses to start if `FLASK_SECRET_KEY` is empty or the insecure default.
- Login takes about the same time whether or not the username exists, and registration does not reveal whether a username or email is already registered.
- Login, registration and verification routes are rate limited.

## Email verification

- Sign-up details wait in `pending_signups`; no account (and no reserved username or email) exists until the code is verified.
- An unverified caller cannot overwrite an existing pending sign-up.
- Codes are stored only as keyed hashes, expire (default 15 minutes) and allow limited attempts. Resends are rate limited.

## Data isolation

Every document, chunk, conversation, job and cloud connection carries an `owner_id`. Routes return `404` for another user's resources, and every vector query includes an owner filter as a second check. Job status and cloud sync routes are owner-scoped, and the owner travels with each job through the Redis queue.

Documents ingested before accounts were enabled have no owner and are not visible to any account.

## Provider credentials

- OAuth scopes are read-only: Google `drive.readonly`; Dropbox `account_info.read`, `files.metadata.read`, `files.content.read`; Notion's Read content capability.
- OAuth state is single-use, expires, and is bound to the initiating user.
- Access and refresh tokens are encrypted at rest (Fernet) and never returned by the API or written to logs. Error messages are redacted of tokens and URL query strings.
- Token refresh is serialized per connection, because Notion rotates both tokens on refresh.
- Disconnecting revokes tokens at the provider (best effort) and deletes them locally.
- Notion signed file URLs are never stored, are fetched fresh before each download, and are not sent the Notion `Authorization` header.
- Downloads are size-limited (`SYNC_MAX_FILE_BYTES`) and validated as PDFs before ingestion.

## Operator responsibilities

- Keep `.env`, OAuth secrets and encryption keys out of version control.
- Use HTTPS in production and set `TRUSTED_PROXY_COUNT` correctly so rate limits see real client IPs.
- Never enable `SYNC_ALLOW_OWNER_OVERRIDE` in production.
- Protect `/metrics` with `METRICS_AUTH_TOKEN` or network rules.

## Reporting a vulnerability

Please report security issues privately through the repository's GitHub **Security** tab (private vulnerability reporting) rather than in a public issue.
