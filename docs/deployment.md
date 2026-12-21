# Deployment

The Flask development server is for local use only. In production, run the app behind a production WSGI server (such as Gunicorn) and a reverse proxy that terminates HTTPS.

## Production checklist

- [ ] `AUTH_ENABLED=true` with `DATABASE_URL` and a long random `FLASK_SECRET_KEY`
- [ ] `SESSION_COOKIE_SECURE=true` (the site is served over HTTPS)
- [ ] `TRUSTED_PROXY_COUNT` set to the number of proxies in front of the app
- [ ] `SYNC_TOKEN_ENCRYPTION_KEY` set explicitly if cloud sync is used
- [ ] `REDIS_URL` set if you run more than one worker or replica
- [ ] `STORAGE_BACKEND=s3` if the container filesystem is not persistent
- [ ] Provider redirect URIs updated for your domain (see [Cloud sync](cloud-sync.md))
- [ ] `METRICS_AUTH_TOKEN` set, or `/metrics` not exposed publicly
- [ ] Secrets stored in the hosting environment, never in the repository

## Processes

| Process | Command | Needed when |
|---|---|---|
| Web | your WSGI server running `app` | always |
| Ingestion worker | `python jobs.py` | `REDIS_URL` is set (otherwise jobs run inside the web process) |
| Cloud sync worker | `python -m cloud_sync.worker` | scheduled cloud sync is wanted |

## Services

| Service | Purpose | Notes |
|---|---|---|
| PostgreSQL | Accounts, documents, conversations, cloud sync state | Required for accounts and cloud sync. Schema is created and migrated automatically by `init_db()` at startup. |
| Redis | Shared rate limits, job queue | Optional. Limits fall back to per-process memory if Redis is unreachable. |
| S3-compatible bucket | Persistent PDF storage | Optional. AWS S3, Supabase, Cloudflare R2, Backblaze B2, MinIO or Google Cloud Storage. |

## Containers and CI/CD

A GitHub Actions workflow (`.github/workflows/cd.yml`) builds the Docker image on every push to `main` and publishes it to GitHub Container Registry as `ghcr.io/<owner>/<repo>` with `latest` and `sha-<short>` tags, using the built-in `GITHUB_TOKEN`.

```bash
docker pull ghcr.io/<owner>/<repo>:latest
docker run --env-file .env -p <host-port>:<container-port> ghcr.io/<owner>/<repo>:latest
```

Use the port exposed by the `Dockerfile`. Pass configuration through the environment, not through files baked into the image.

## Monitoring

- `GET /metrics` exposes `http_requests_total`, `http_request_duration_seconds` and `gemini_tokens_total` for Prometheus.
- Each Gemini call logs its token usage, and non-streaming responses include an `X-Gemini-Tokens` header.
- Optional Sentry (`SENTRY_DSN`) and OpenTelemetry (`OTEL_EXPORTER_OTLP_ENDPOINT`) integrations are skipped when unset.

## Upgrading

Pull the new image or code, restart the web process and workers, and let `init_db()` apply additive migrations. Back up the database before upgrading. Do not rotate `SYNC_TOKEN_ENCRYPTION_KEY` or `FLASK_SECRET_KEY` without planning for reconnects and re-login.
