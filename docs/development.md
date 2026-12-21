# Development

## Running the tests

```bash
pytest
```

The suite mocks external services (Gemini, Redis, cloud providers), so it needs no credentials or network access. It covers uploads and ZIP handling, background jobs, authentication and ownership isolation, email verification, retrieval filters, citations, and cloud sync (authorization, ownership, synchronization and failure handling for each provider). Run it before every commit.

Useful variations:

```bash
pytest -q -x                              # stop at the first failure
pytest tests/test_cloud_sync_notion.py -q # one file
```

## Project layout

| Path | Contents |
|---|---|
| `app.py` | Flask app and routes |
| `auth.py` | Accounts, sessions, tokens, email verification |
| `mailer.py` | SMTP mailer |
| `jobs.py` | Background ingestion queue and worker |
| `config.py` | Settings |
| `cloud_sync/` | Providers, routes, service, store, sync engine, worker |
| `pipeline/` | PDF ingestion |
| `retrieval/`, `generation/` | Chunk retrieval and Gemini answers |
| `vectorstore/` | ChromaDB and pgvector |
| `db/` | Schema and queries |
| `templates/`, `static/` | Frontend |
| `tests/` | Automated tests |

## Adding a cloud provider

1. Create `cloud_sync/providers/<name>.py` implementing the provider interface in `providers/base.py`: authorization URL, code exchange, refresh, revoke, source listing, PDF listing and download.
2. Register it in `providers/__init__.py` and add its settings to `cloud_sync/config.py`.
3. Add its callback path to the redirect map in `cloud_sync/routes.py` and its labels to the provider metadata (the UI reads them).
4. Write tests with all HTTP mocked, including authorization, token refresh, change detection, ownership isolation and failure handling.
5. Document it under `docs/integrations/` and verify it against a real developer app and account.

## Conventions

- Tests must pass before committing.
- Keep secrets out of commits, logs, error messages and API responses.
- Every new route that touches user data must be owner-scoped.
