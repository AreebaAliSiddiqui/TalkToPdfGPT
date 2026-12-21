# Configuration reference

All settings are environment variables, read from the process environment or a `.env` file. Only `GEMINI_API_KEY` is required. Booleans accept `true` or `false`.

## Core

| Variable | Default | Description |
|---|---|---|
| `GEMINI_API_KEY` | none (required) | Google Gemini API key |
| `DATABASE_URL` | unset | PostgreSQL connection string. Required for accounts and cloud sync. |
| `API_AUTH_TOKEN` | unset | Optional shared bearer token for single-tenant deployments |
| `PORT` | `7860` (Gradio) | Port for the Gradio interface |

## Accounts

Enable per-user libraries, chats, jobs and cloud connections. See [Security](security.md).

| Variable | Default | Description |
|---|---|---|
| `AUTH_ENABLED` | `false` | Turn on per-user accounts. Requires `DATABASE_URL`. |
| `FLASK_SECRET_KEY` | insecure default | Signs sessions, API tokens and code hashes. With `AUTH_ENABLED=true` the app refuses to start if this is empty or the default. |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` when served over HTTPS |
| `AUTH_TOKEN_MAX_AGE_SECONDS` | `604800` | Lifetime of API bearer tokens (7 days) |

## Email verification

Active when `SMTP_HOST` and `MAIL_FROM` are set.

| Variable | Default | Description |
|---|---|---|
| `SMTP_HOST` | unset | SMTP relay host (for example `smtp-relay.brevo.com`) |
| `SMTP_PORT` | `587` | `465` uses implicit TLS; any other port uses STARTTLS |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | unset | SMTP credentials |
| `MAIL_FROM` | unset | Verified sender address |
| `MAIL_FROM_NAME` | `Talk to PDF` | Sender display name |
| `EMAIL_VERIFICATION_REQUIRED` | `true` | Set `false` to keep SMTP configured but skip verification |
| `EMAIL_VERIFICATION_CODE_TTL_SECONDS` | `900` | Code lifetime |
| `EMAIL_VERIFICATION_MAX_ATTEMPTS` | `5` | Wrong guesses allowed per code |
| `EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS` | `60` | Minimum gap between codes per account |

## Rate limiting and token budgets

| Variable | Default | Description |
|---|---|---|
| `RATE_LIMIT_REQUESTS` | see `config.py` | Requests allowed per window on `/upload`, `/ask`, `/ask/stream` and auth routes |
| `RATE_LIMIT_WINDOW_SECONDS` | see `config.py` | Window length |
| `REDIS_URL` | unset | Share limits across workers and replicas (for example `rediss://default:<password>@<host>:6379`) |
| `REDIS_KEY_PREFIX` | `talktopdf` | Key prefix |
| `TOKEN_BUDGET_PER_DAY` | `0` (off) | Per-client daily Gemini token cap. Exceeding it returns `429` with `Retry-After`. |
| `TRUSTED_PROXY_COUNT` | `0` | Number of reverse proxies in front of the app, so client IPs are read correctly |

## Background ingestion

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | unset | Enables the Redis queue. Run `python jobs.py` as a worker. |
| `INGEST_JOB_TTL_SECONDS` | `604800` | How long job status is kept in Redis (7 days) |

## PDF storage

| Variable | Default | Description |
|---|---|---|
| `PDF_STORAGE_DIR` | `./data/pdfs` | Local PDF directory (a cache when using S3) |
| `STORAGE_BACKEND` | `local` | `local` or `s3`. `s3` requires `boto3`. |
| `S3_BUCKET` | unset | Bucket name |
| `S3_PREFIX` | `pdfs` | Key prefix |
| `S3_ENDPOINT_URL` | unset | Omit for AWS S3. Use the provider endpoint for Supabase, Cloudflare R2, Backblaze B2, MinIO or Google Cloud Storage. |
| `S3_REGION` | unset | Region |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | unset | Credentials |

## Cloud sync

See [Cloud sync](cloud-sync.md) and the per-provider guides for setup.

| Variable | Default | Description |
|---|---|---|
| `SYNC_TOKEN_ENCRYPTION_KEY` | derived from `FLASK_SECRET_KEY` | Fernet key for encrypting provider tokens. Set explicitly in production. |
| `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` / `GOOGLE_OAUTH_REDIRECT_URI` | unset | [Google Drive](integrations/google-drive.md) |
| `DROPBOX_APP_KEY` / `DROPBOX_APP_SECRET` / `DROPBOX_REDIRECT_URI` | unset | [Dropbox](integrations/dropbox.md) |
| `NOTION_CLIENT_ID` / `NOTION_CLIENT_SECRET` / `NOTION_REDIRECT_URI` | unset | [Notion](integrations/notion.md) |
| `SYNC_INTERVAL_SECONDS` | `900` | How often a source becomes due for scheduled sync |
| `SYNC_WORKER_POLL_SECONDS` | `60` | Worker polling interval |
| `SYNC_MAX_FILE_BYTES` | `10485760` | Maximum size of an imported PDF (10 MB) |
| `SYNC_OAUTH_STATE_TTL_SECONDS` | see `config.py` | Lifetime of the single-use OAuth state |
| `SYNC_CLAIM_TTL_SECONDS` | see `config.py` | Per-file claim lifetime that prevents duplicate concurrent processing |
| `SYNC_HTTP_ATTEMPTS` / `SYNC_FILE_ATTEMPTS` / `SYNC_RETRY_BACKOFF_SECONDS` | see `config.py` | Retry behavior for provider and download failures |
| `SYNC_ALLOW_OWNER_OVERRIDE` | `0` | Allows an `X-Sync-Owner-Id` header. For local testing only; never enable in production. |

Generate an encryption key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Do not rotate `SYNC_TOKEN_ENCRYPTION_KEY` while connections exist, or users must reconnect.

## Monitoring

| Variable | Default | Description |
|---|---|---|
| `METRICS_ENABLED` | `true` | Serve Prometheus metrics at `/metrics` |
| `METRICS_AUTH_TOKEN` | unset | Require this bearer token for `/metrics` |
| `SENTRY_DSN` | unset | Enable Sentry (requires `sentry-sdk[flask]`) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Enable OpenTelemetry tracing (requires the OpenTelemetry packages) |
