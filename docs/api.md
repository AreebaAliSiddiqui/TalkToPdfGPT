# API reference

The web UI uses the same HTTP API. Cloud sync endpoints are documented in [Cloud sync](cloud-sync.md#api).

## Authentication

| Deployment | How to authenticate |
|---|---|
| Default (single tenant) | None, or `Authorization: Bearer <API_AUTH_TOKEN>` when that variable is set |
| `AUTH_ENABLED=true` | Browser session cookie from `/login`, or `Authorization: Bearer <token>` from `POST /auth/login` |

With accounts enabled, protected routes return `401` when unauthenticated, and another user's resource IDs return `404`.

## Accounts

| Method | Path | Description |
|---|---|---|
| `POST` | `/auth/register` | Create an account (`username`, `email`, `password`). With email verification enabled, returns `202` and sends a 6-digit code. |
| `POST` | `/auth/verify-code` | Confirm the code (`email`, `code`). Creates the account, signs in and returns `201`. |
| `POST` | `/auth/resend-verification` | Send a new code (`email`). The response is the same whether or not a sign-up is pending. |
| `POST` | `/auth/login` | Sign in with username or email and `password`. Returns a bearer `token`. |
| `POST` | `/auth/logout` | End the session and revoke outstanding bearer tokens |
| `GET` | `/auth/me` | The signed-in user |

## Upload and jobs

| Method | Path | Description |
|---|---|---|
| `POST` | `/upload` | Multipart upload of a PDF or ZIP. Returns `202` with `job_id` and `status_url`. |
| `GET` | `/jobs/<job_id>` | Job `status` (`queued`, `processing`, `completed`, `failed`), `stage`, `progress` and, when finished, `document_id` |

Example:

```bash
curl -i -F "file=@report.pdf" http://127.0.0.1:5000/upload
curl http://127.0.0.1:5000/jobs/<job_id>
```

## Documents

| Method | Path | Description |
|---|---|---|
| `GET` | `/documents` | List the caller's documents |
| `GET` | `/documents/<id>/page/<n>` | Render a page preview (optional `dpi` query parameter) |
| `DELETE` | `/documents/<id>` | Delete the document, its vectors and its stored PDF |

Documents also support rename, insights and quiz generation; see the route list in `app.py`.

## Questions and conversations

| Method | Path | Description |
|---|---|---|
| `POST` | `/ask` | Ask a question about a document and receive an answer with sources |
| `POST` | `/ask/stream` | Same, streamed |
| `GET` | `/conversations` | List the caller's conversations |

`/ask` takes a JSON body with the question, the document ID and the answer mode. Source references are returned as page and chunk numbers.

## Operations

| Method | Path | Description |
|---|---|---|
| `GET` | `/ready` | Readiness, including Redis status when configured |
| `GET` | `/metrics` | Prometheus metrics (see `METRICS_AUTH_TOKEN`) |

## Errors

| Situation | Status |
|---|---:|
| Missing file, empty filename, non-PDF file | 400 |
| Missing question or document | 400 |
| Unauthenticated request (accounts enabled) | 401 |
| Another user's document, conversation or job | 404 |
| File exceeds the upload limit | 413 |
| Rate limit or daily token budget exceeded | 429 (with `Retry-After`) |
| AI, embedding, retrieval or generation service unavailable | 503 |
| Unexpected server error | 500 |

Failed uploads are cleaned up, and failed jobs report a readable error instead of staying in `processing`.
