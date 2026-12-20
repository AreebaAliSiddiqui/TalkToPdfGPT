# TalktoPdfGPT

**A Retrieval-Augmented Generation (RAG) application that lets users upload PDFs, sync them from cloud drives, and ask questions grounded in their content.**

🔗 **Live Demo:** [talktopdfgpt.duckdns.org](https://talktopdfgpt.duckdns.org/)

TalktoPdfGPT is an AI application built with Python, Flask, Google Gemini, and ChromaDB (or pgvector). It processes PDF documents (including scanned PDFs through OCR), converts their content into searchable vector representations, retrieves relevant chunks, and generates answers grounded in the retrieved context, with page-level source citations.

The application answers using the selected document rather than relying on the language model's general knowledge. When relevant information cannot be found, it reports that the information was not found in the provided PDF.

## Features

### 📄 Upload and Ingestion
- Upload single PDFs or **ZIP batches** of PDFs. Non-PDF files inside a ZIP are skipped, corrupt archives return a clear error, and valid PDFs are still ingested when others in the same ZIP fail (failures are reported per file).
- **Text and OCR** processing: text PDFs are parsed with `pypdf`, scanned or image-only PDFs go through OCR.
- **Async background ingestion:** `POST /upload` returns `202 Accepted` with a `job_id`; the UI shows live progress and auto-selects the document when it finishes.
- Validate file types, reject missing or empty submissions, and enforce upload size limits.
- Duplicate detection so the same file is not ingested twice.

### 💬 RAG Question Answering
- Ask questions about the selected document and receive context-grounded answers from Google Gemini.
- Streaming answers (`/ask/stream`) and persistent conversation history.
- Source page and chunk references alongside answers, with page previews and citation highlighting.
- Out-of-document questions are answered with a "not found in the provided PDF" message.
- Document insights and quiz generation.

### 📋 Contract & Compliance Playbook Auditor
- Run an audit playbook (NDA and MSA presets, plus custom rules) against an uploaded contract.
- Each rule receives a verified status: **Pass**, **Warning**, **Missing**, or **Unable to assess**, with quoted evidence and a clickable page citation.
- Invalid or excessive custom rules are rejected safely.

### ☁️ Cloud Sync (Google Drive, Dropbox, Notion)
- Connect your own account with read-only OAuth 2.0, pick a folder (or Notion page), and PDFs are imported automatically.
- New and updated files are detected, duplicates are skipped, and sync state survives restarts.
- Tokens are encrypted at rest and never returned by the API or written to logs.
- See [Cloud Sync](#cloud-sync-google-drive-dropbox--notion) for setup.

### 👤 Per-User Accounts (optional)
- Username or email sign-in with optional email verification.
- Each user gets a private document library, chat history, jobs, and cloud connections.
- Other users' IDs return `404`; unauthenticated requests return `401`.

### 🛡️ Reliability and Security
- Explicit error responses for upload, ingestion, retrieval, and generation failures.
- Rate limiting per client IP (in-memory or Redis) and optional per-client daily token budgets.
- Prometheus metrics, optional Sentry and OpenTelemetry, and automated container publishing from CI.
- Document isolation: retrieval is restricted to the selected document (and to the owner when accounts are enabled).

### 🎨 User Interface
- Chat-style interface with document list, upload area (PDF or ZIP), live ingestion progress, and loading indicators.
- Source references, page previews, clear chat, and a responsive layout for smaller screens.

### 🧪 Automated Testing
The pytest suite (200+ tests) covers upload validation, ZIP handling, async ingestion jobs, authentication and ownership isolation, email verification, retrieval filters, citation highlighting, and cloud sync (authorization, ownership, synchronization, and failure handling for each provider).

## Live Demo

**[Open TalktoPdfGPT](https://talktopdfgpt.duckdns.org/)**

The application is deployed and has been tested live with PDF upload, question answering, and an out-of-document question (an unrelated question about Friedrich Nietzsche returned a message that the information was not found in the provided PDF, demonstrating document grounding).

## How It Works

### Document ingestion

1. **Upload:** The user uploads a PDF or ZIP; the request returns immediately with a `job_id`.
2. **Background job:** A worker parses the PDF (`pypdf`, with OCR for scanned pages).
3. **Chunking:** The extracted text is divided into manageable chunks.
4. **Embeddings:** Gemini converts chunks into vector representations.
5. **Vector storage:** ChromaDB (or pgvector) stores the vectors with document and owner metadata.

### Question answering

1. **Question input:** The user asks a question about the selected PDF.
2. **Query embedding:** The question is converted into a vector.
3. **Similarity retrieval:** Relevant chunks are retrieved from the active document (filtered by owner when accounts are enabled).
4. **Answer generation:** Gemini generates an answer from the retrieved context.
5. **Source attribution:** The application returns page and chunk references.

```text
PDF / ZIP Upload  ->  202 + job_id  ->  Background worker
                                            |
                                            v
                              PDF Parsing (pypdf / OCR)
                                            |
                                            v
                         Chunking -> Gemini Embeddings -> Vector Store


User Question -> Query Embedding -> Chunk Retrieval -> Gemini Answer -> Answer + Citations
```

## Tech Stack

| Component | Technologies |
|---|---|
| Language | Python |
| Web application | Flask |
| Alternative interface | Gradio (single-tenant) |
| AI model and embeddings | Google Gemini (Google GenAI Python SDK) |
| Vector store | ChromaDB, optional pgvector |
| Database | PostgreSQL (accounts, conversations, jobs, cloud sync) |
| Text chunking | LangChain Text Splitters |
| PDF processing | pypdf, OCR |
| Job queue | In-process worker, or Redis with a dedicated worker |
| Cloud sync | Google Drive, Dropbox, Notion (OAuth 2.0) |
| Frontend | HTML, CSS, JavaScript |
| Testing | pytest |
| Containerization and CI/CD | Docker, GitHub Actions, GHCR |
| Live site | talktopdfgpt.duckdns.org |

## Project Structure

```text
TalktoPdfGPT/
├── app.py                  # Flask app and routes
├── auth.py                 # Accounts, sessions, tokens, email verification
├── mailer.py               # SMTP mailer for verification codes
├── jobs.py                 # Background ingestion queue and worker
├── config.py
├── gradio_app.py
├── cloud_sync/             # Google Drive, Dropbox, Notion sync
│   ├── providers/
│   ├── routes.py
│   ├── service.py
│   ├── store.py
│   ├── sync_engine.py
│   └── worker.py
├── db/
│   └── database.py
├── pipeline/
│   └── ingest.py
├── ingestion/
├── embeddings/
├── retrieval/
├── generation/
├── vectorstore/
│   ├── chroma_store.py
│   └── pgvector_store.py
├── templates/
│   ├── index.html
│   └── login.html
├── static/
├── tests/
├── Dockerfile
├── requirements.txt
└── README.md
```

*Note: Local data and generated vector-store files may be created at runtime and are excluded from the repository.*

## Getting Started

### 1. Clone the repository

```bash
git clone https://github.com/AreebaAliSiddiqui/TalkToPdfGPT.git
cd TalkToPdfGPT
```

### 2. Create a virtual environment

```bash
python -m venv .venv
```

Activate it on Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Create a `.env` file in the project root:

```env
GEMINI_API_KEY=your_gemini_api_key
```

Replace the placeholder with your own Gemini API key. Never commit the `.env` file or expose API credentials publicly. Optional features (accounts, Redis, S3 storage, cloud sync) are configured with the variables described below.

### 5. Run the application

```bash
python app.py
```

The Flask application is typically available at `http://127.0.0.1:5000`. For the Gradio interface used by the Docker deployment, run `python gradio_app.py` (port from the `PORT` variable, default `7860`).

## Running Tests

```bash
pytest
```

The suite covers application setup, upload and ZIP validation, async ingestion, authentication and ownership isolation, email verification, retrieval and generation failures, citation highlighting, and cloud sync for each provider. Tests mock external services, so no real credentials or network access are required.

## Error Handling

| Situation | HTTP status |
|---|---:|
| Missing uploaded file, empty filename, non-PDF file | 400 |
| Missing question or document | 400 |
| Unauthenticated request when accounts are enabled | 401 |
| Another user's document, conversation, or job | 404 |
| File exceeds the upload limit | 413 |
| Rate limit or daily token budget exceeded | 429 |
| AI, embedding, retrieval, or generation service unavailable | 503 |
| Unexpected server error | 500 |

Uploaded files are removed when ingestion fails, and failed jobs report a readable error instead of hanging.

## Source Attribution

When relevant chunks are retrieved, the application returns the page number and chunk number. Clicking a citation opens the correct PDF page in the viewer, so users can verify answers against the original document.

## Security and Configuration

Sensitive configuration is supplied through environment variables rather than committed to the repository. The following must remain excluded from version control:

```text
.env
.venv/
__pycache__/
chroma_db/
data/
```

API credentials, OAuth client secrets, and encryption keys must never be committed. Production deployments should configure secrets through the hosting environment.

### Per-user accounts (optional)

By default the app runs single-tenant (optionally protected by a shared `API_AUTH_TOKEN`). Set the following to give every user a private document library and chat history:

```env
AUTH_ENABLED=true
DATABASE_URL=postgresql://...        # required: stores users and ownership
FLASK_SECRET_KEY=<long random value>  # signs session cookies and API tokens
SESSION_COOKIE_SECURE=true            # when served over HTTPS
AUTH_TOKEN_MAX_AGE_SECONDS=604800     # optional, API token lifetime (default 7 days)
```

- The app **refuses to start** with `AUTH_ENABLED=true` if `FLASK_SECRET_KEY` is empty or the insecure default.
- Browser users sign in at `/login`; the session is an HTTP-only, `SameSite=Lax` cookie.
- API clients call `POST /auth/login` (or `/auth/register`) with `{"username", "password"}` and send the returned `token` as `Authorization: Bearer <token>`. Logging out revokes outstanding bearer tokens.
- Every document chunk (Chroma / pgvector metadata) and every `documents`, `conversations`, job, and cloud-sync row is tagged with `owner_id`. Listing, querying, previewing, renaming, deleting, job status, and sync are scoped to the signed-in user; other users' IDs return `404`.
- Registration responses do not reveal whether a username or email is already registered.
- Documents ingested before auth was enabled have no owner and are not visible to any account.

#### Email verification (optional)

Configure any SMTP relay (for example Brevo's free plan: 300 emails/day, no credit card) and new accounts must confirm their email before signing in:

```env
SMTP_HOST=smtp-relay.brevo.com
SMTP_PORT=587                         # 465 = implicit TLS, anything else = STARTTLS
SMTP_USERNAME=<SMTP login>
SMTP_PASSWORD=<SMTP key>
MAIL_FROM=<verified sender address>
MAIL_FROM_NAME=Talk to PDF            # optional
EMAIL_VERIFICATION_REQUIRED=true      # default; set false to keep SMTP but skip verification
EMAIL_VERIFICATION_CODE_TTL_SECONDS=900          # optional, code lifetime (15 min)
EMAIL_VERIFICATION_MAX_ATTEMPTS=5                # optional, wrong guesses allowed per code
EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS=60    # optional, minimum gap between codes per account
```

- Sign-up (`POST /auth/register` with `username`, `email`, `password`) returns `202` and emails a 6-digit code. **No account is created yet**: the details wait in `pending_signups`, so an unverified sign-up never reserves a username or email, and another caller cannot overwrite a pending sign-up.
- In the browser, sign-up then moves to a separate **Verify your email** screen (`/verify`) with "Resend code" and "Change details".
- `POST /auth/verify-code` with `{"email": "...", "code": "123456"}` creates the account (already verified), signs the user in and returns `201`. Codes are stored only as keyed hashes, expire after 15 minutes and allow 5 attempts.
- `POST /auth/resend-verification` emails a new code and voids the old one (60 s cooldown per email; sign-ups and resends share a limit of 5 emails per 10 minutes per IP; same response whether or not a sign-up is pending).
- Users can sign in with their username or email.
- Without `SMTP_HOST`/`MAIL_FROM`, verification is off and sign-up works as before.

### Rate limiting and token budgets

`/upload`, `/ask` and `/ask/stream` are rate limited per client IP (`RATE_LIMIT_REQUESTS` per `RATE_LIMIT_WINDOW_SECONDS`). By default limits live in process memory, so each Gunicorn worker or replica counts separately. Point the app at Redis to share them:

```env
REDIS_URL=rediss://default:<password>@<host>:6379   # e.g. a free Upstash database
REDIS_KEY_PREFIX=talktopdf                          # optional
TOKEN_BUDGET_PER_DAY=200000                         # optional per-client daily Gemini token cap (0 = off)
TRUSTED_PROXY_COUNT=1                               # when behind a load balancer / reverse proxy
```

- If Redis becomes unreachable, limits fall back to per-process memory instead of failing requests; `/ready` reports `"redis": "connected" | "unreachable"`.
- Every Gemini generation call logs its token usage, and non-streaming responses include an `X-Gemini-Tokens` header.
- With `TOKEN_BUDGET_PER_DAY` set, `/ask`, `/ask/stream` and the insights/quiz endpoints return `429` (with `Retry-After`) once a client's tokens for the current UTC day are used up. Usage is charged after each call, so the last request of the day may run slightly over.

### Background PDF ingestion

`POST /upload` queues PDF ingestion and returns `202 Accepted` with a `job_id` and `status_url`, so large or OCR-heavy PDFs no longer block the HTTP request. Poll `GET /jobs/<job_id>` for `status` (`queued`, `processing`, `completed`, or `failed`), `stage`, `progress`, and the resulting `document_id`. The web UI polls automatically, displays live progress, and selects the document when ready. With accounts enabled, jobs are owner-scoped and another user's `job_id` returns `404`.

Without `REDIS_URL`, ingestion runs in an in-process background worker (suitable for a single process; job state is lost on restart). For multi-worker or multi-replica deployments, set `REDIS_URL` and run a dedicated worker alongside the web process:

```bash
python jobs.py
```

The worker consumes queued jobs from Redis (including the owner of each job); job status is stored in Redis for 7 days (`INGEST_JOB_TTL_SECONDS`). If Redis is unavailable, the app falls back to the in-process worker.

### Persistent PDF storage (optional)

Uploaded PDFs are kept in `PDF_STORAGE_DIR` (default `./data/pdfs`), which is lost when a stateless container restarts. To keep them, point the app at any S3-compatible bucket and make sure `boto3` is installed:

```env
STORAGE_BACKEND=s3                 # local (default) | s3
S3_BUCKET=talktopdf
S3_PREFIX=pdfs                     # optional key prefix (default "pdfs")
S3_ENDPOINT_URL=https://<project-ref>.storage.supabase.co/storage/v1/s3   # omit for AWS S3
S3_REGION=<region>
S3_ACCESS_KEY_ID=...
S3_SECRET_ACCESS_KEY=...
```

Works with AWS S3, Supabase Storage, Cloudflare R2, Backblaze B2, MinIO, and Google Cloud Storage (via `https://storage.googleapis.com` with HMAC keys). With `s3` enabled, the local directory becomes a cache: PDFs are uploaded on ingest, re-downloaded on demand for page previews after a restart, and deleted from the bucket together with their vectors on `DELETE /documents/<id>`.

### Automated CD & Monitoring

- **Container Publishing (`.github/workflows/cd.yml`):** On every push to `main` (or manual dispatch), GitHub Actions builds and publishes the Docker image to `ghcr.io/<owner>/<repo>` tagged with `latest` and `sha-<short>` using the built-in `GITHUB_TOKEN` (no external API key required; free for public repositories).
- **Prometheus Metrics (`GET /metrics`):** Enabled by default with zero external dependencies or API keys. Exports `http_requests_total`, `http_request_duration_seconds` histograms, and `gemini_tokens_total`. Set `METRICS_AUTH_TOKEN` to require a bearer token or `METRICS_ENABLED=false` to disable.
- **Sentry & OpenTelemetry (optional):** Set `SENTRY_DSN` (with optional `sentry-sdk[flask]` installed) for error tracking, or `OTEL_EXPORTER_OTLP_ENDPOINT` (with optional OpenTelemetry packages installed) for distributed tracing. Both are safely skipped when unset or when optional SDKs are not installed.

## Cloud Sync (Google Drive, Dropbox & Notion)

The **Cloud Sync** panel in the sidebar connects a Google Drive, Dropbox, or Notion account with read-only OAuth access, lets you choose a folder (or Notion page), and imports its PDFs into the existing ingestion pipeline. For Google Drive and Dropbox, only PDF files directly inside the selected folder are processed; subfolders are not traversed. Dropbox folder listings include nested folders with their paths so they can be selected directly. For Notion, the selected page and its nested/child pages are traversed for Notion-hosted PDFs.

All three providers have been verified manually against real accounts.

### Google Cloud setup

1. Enable the Google Drive API in a Google Cloud project.
2. Create an OAuth 2.0 **Web application** client and add this authorized redirect URI:
   `http://localhost:5000/sync/google_drive/callback` (replace with your deployed origin).
3. Set the server environment variables:

```env
GOOGLE_OAUTH_CLIENT_ID=<web client id>
GOOGLE_OAUTH_CLIENT_SECRET=<web client secret>
GOOGLE_OAUTH_REDIRECT_URI=http://localhost:5000/sync/google_drive/callback
SYNC_TOKEN_ENCRYPTION_KEY=<Fernet key>
DATABASE_URL=postgresql://...
```

### Dropbox setup

1. In the Dropbox App Console, create an app with **Scoped access** and the access type that fits your use case (App folder or Full Dropbox).
2. In the app's **Permissions** tab, enable only `account_info.read`, `files.metadata.read`, and `files.content.read`.
3. In the app's **Settings** tab, add this exact OAuth 2 redirect URI:
   `http://localhost:5000/sync/dropbox/callback` (replace with your deployed origin, including scheme, host, port, and path).
4. Set the server environment variables (Dropbox calls these the **App key** and **App secret**):

```env
DROPBOX_APP_KEY=<Dropbox App key>
DROPBOX_APP_SECRET=<Dropbox App secret>
DROPBOX_REDIRECT_URI=http://localhost:5000/sync/dropbox/callback
SYNC_TOKEN_ENCRYPTION_KEY=<Fernet key>
DATABASE_URL=postgresql://...
```

The legacy names `DROPBOX_OAUTH_CLIENT_ID`, `DROPBOX_OAUTH_CLIENT_SECRET`, and `DROPBOX_OAUTH_REDIRECT_URI` are also accepted as fallbacks.

### Notion setup

1. In the Notion Integrations dashboard, create a **Public integration**.
2. Under **Capabilities**, enable **Read content** only (do not enable insert or update capabilities).
3. Under **OAuth Domain & URIs**, add this exact redirect URI:
   `http://localhost:5000/sync/notion/callback` (replace with your deployed origin, including scheme, host, port, and path).
4. Set the server environment variables:

```env
NOTION_CLIENT_ID=<Notion OAuth client ID>
NOTION_CLIENT_SECRET=<Notion OAuth client secret>
NOTION_REDIRECT_URI=http://localhost:5000/sync/notion/callback
SYNC_TOKEN_ENCRYPTION_KEY=<Fernet key>
DATABASE_URL=postgresql://...
```

5. Share the Notion pages you want to sync with the integration (in Notion: page **...** menu -> **Connections** -> add your integration).

**Notion limitations:**

- **Notion-hosted PDFs only:** only `pdf` blocks of type `file`, and `file` blocks of type `file` whose filename ends in `.pdf`, are imported. Add PDFs with `/file` or `/pdf` and the **Upload file** option; importing a PDF as a Notion page converts it to text, which cannot be synced.
- **No external links:** external URL PDFs are excluded.
- **No database file properties:** `child_database` blocks and database file properties are ignored.
- **Search may lag:** Notion's Search API is incomplete and eventually consistent, so newly shared pages may take a moment to appear in the page picker.
- **No content checksum:** blocks are versioned by `last_edited_time` (`modified:<timestamp>`). Replacing a file without changing its block's `last_edited_time` may not be detected.
- **One workspace per user:** reconnecting the same workspace keeps synced pages; reconnecting a different workspace revokes the old connection and replaces its synced pages.
- Signed file URLs are never stored and are re-fetched before every download without sending the Notion `Authorization` header to the file host.

### Encryption key

Generate a Fernet key once with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and keep it secret. If `SYNC_TOKEN_ENCRYPTION_KEY` is omitted, tokens are encrypted with a key derived from `FLASK_SECRET_KEY` and a warning is logged; set an explicit key in production and do not rotate it while connections exist (otherwise users must reconnect). OAuth access and refresh tokens are encrypted at rest and are never returned by the API or written to logs.

### Sync behavior

- OAuth state is single-use, expires after `SYNC_OAUTH_STATE_TTL_SECONDS`, and is bound to the initiating owner. Google requests only `https://www.googleapis.com/auth/drive.readonly`. Dropbox requests offline access with only `account_info.read`, `files.metadata.read`, and `files.content.read`. Notion uses the integration's Read content capability. No provider requests write access.
- Use the **Cloud Sync** panel to select a provider, connect an account, pick a folder or page, and click **Sync now**. `POST /sync/sources/<source_id>/run` performs an immediate sync in the request. Multiple connected accounts appear separately by provider and account.
- Files are tracked by provider file ID. Google Drive uses the MD5 checksum, falling back to modified time/size. Dropbox uses the file revision, falling back to content hash and then modified time/size. Notion uses the block's last-edited time. Unchanged files are skipped, changed files are re-ingested, and the mapping is updated. Old document versions are left in the library rather than deleted automatically.
- Concurrent syncs for the same source use per-file database claims (`SYNC_CLAIM_TTL_SECONDS`) so a file is not downloaded twice. Transient cloud/download failures are retried (`SYNC_HTTP_ATTEMPTS`, `SYNC_FILE_ATTEMPTS`, `SYNC_RETRY_BACKOFF_SECONDS`), including rate-limit responses with `Retry-After`.
- Token refresh is serialized per connection, which matters for Notion because refreshing rotates both the access and refresh token.
- If a user deletes an imported document locally, its sync mapping is cleared and the next sync imports it again if it still exists in the cloud. Removing a synced folder or disconnecting the account keeps already imported documents. Disconnecting revokes the provider token when possible and deletes the stored tokens.
- If a provider revokes or expires access, the connection is marked `needs_reauth`; use the **Reconnect** button for that provider. A failed sync records counts and a redacted error on the source and its latest run; tokens and signed URLs never appear in error text.
- Uploaded PDFs are subject to `SYNC_MAX_FILE_BYTES` (default 10 MB), and downloads are validated as PDFs before ingestion.

### Scheduled syncs

For scheduled syncs, run the polling worker (no webhooks):

```bash
python -m cloud_sync.worker --once          # one pass over due sources
python -m cloud_sync.worker                 # loop, polling every SYNC_WORKER_POLL_SECONDS (default 60)
python -m cloud_sync.worker --force --once  # ignore SYNC_INTERVAL_SECONDS for this pass
```

Sources become due after `SYNC_INTERVAL_SECONDS` (default 900). Set `DATABASE_URL` when running the web app and worker as separate processes so they share connections, sources, and run history; without it, Cloud Sync state is process-local memory intended only for local single-process development. Cloud sync tables are created by `init_db()` alongside the existing schema.

### Manual verification of a provider

Live OAuth is not exercised by the mocked automated tests, so verify each provider with your own developer app and test account:

1. Put the provider's variables in `.env`, restart the app, and confirm `GET /sync/providers` shows it with `"configured": true` and no `missing_configuration` entries.
2. Open **Cloud Sync**, select the provider, and click **Connect**. Authorize and confirm you return to the app connected, with no tokens in the URL, page source, or `/sync/connections` response.
3. Add a small test PDF in a folder (or Notion page), select it, click **Add**, then **Sync now**. Confirm the PDF appears in the library and the run reports one import.
4. Click **Sync now** again and confirm the unchanged file is skipped. Replace the PDF's contents, sync again, and confirm the mapping updates without creating a duplicate.
5. Delete the PDF from the cloud and sync again; already imported documents should remain. Disconnect and confirm the connection is removed and the provider no longer lists the app as connected.

### Cloud Sync API

All endpoints are under `/sync` and follow the app's authentication settings (session or bearer token when `AUTH_ENABLED=true`, `API_AUTH_TOKEN` when configured). The OAuth callback is exempt from login and is secured by single-use state.

```text
GET    /sync/providers
POST   /sync/<provider>/connect
GET    /sync/<provider>/callback
GET    /sync/connections
DELETE /sync/connections/<connection_id>
GET    /sync/connections/<connection_id>/folders
POST   /sync/connections/<connection_id>/sources      {"folder_id": "..."}
GET    /sync/sources
GET    /sync/sources/<source_id>                      files + recent runs
DELETE /sync/sources/<source_id>
POST   /sync/sources/<source_id>/run
GET    /sync/sources/<source_id>/runs
```

Sync data is owner-scoped. With `AUTH_ENABLED=true` the owner is the signed-in user, so one user can never see or use another user's connections, sources, or synced files. With auth disabled the owner defaults to `local`, and `SYNC_ALLOW_OWNER_OVERRIDE=1` enables an `X-Sync-Owner-Id` header for local testing only. Do not enable the override in production.

## Current Status

### Application Development

- [x] PDF ingestion pipeline with OCR and async background jobs
- [x] Batch ZIP upload
- [x] Text extraction, chunking, and Gemini embeddings
- [x] ChromaDB / pgvector storage with document- and owner-scoped retrieval
- [x] Gemini answer generation with streaming and conversation history
- [x] Source citations with page previews
- [x] Contract & Compliance Playbook Auditor
- [x] Per-user accounts with email verification
- [x] Cloud Sync: Google Drive, Dropbox, Notion
- [x] Rate limiting, token budgets, and metrics
- [x] Automated test suite and CI

### Deployment

- [x] Docker configuration
- [x] Container publishing to GHCR
- [x] Live deployment at [talktopdfgpt.duckdns.org](https://talktopdfgpt.duckdns.org/)
- [x] Live PDF upload, question answering, and out-of-document question tested

**Status: Deployed and live-tested.**

## Future Improvements

- Notion database file properties and external file URLs
- Multiple Notion workspaces per user
- Migration script to assign documents and chats created before auth to an owner
- Per-user support in the Gradio interface
- Password-change flow with token revocation, and optional OAuth sign-in providers
- Webhook-triggered cloud sync (currently polling)

## Why RAG?

A general-purpose language model can answer questions about text supplied directly in a prompt. Retrieval-Augmented Generation adds an explicit retrieval layer that selects relevant information from a document before the model generates its response.

TalktoPdfGPT uses this architecture to:

- Find relevant sections of an uploaded PDF.
- Restrict retrieval to the selected document (and its owner).
- Provide retrieved passages as context to Gemini.
- Return source metadata with answers so they can be checked against the original.
- Report when information is not found instead of guessing.

## Author

**Areeba Ali Siddiqui**

Computer Science student and AI/ML developer.

**Project focus:** Python · RAG · LLMs · Google Gemini · ChromaDB · PDF Processing · AI Engineering
