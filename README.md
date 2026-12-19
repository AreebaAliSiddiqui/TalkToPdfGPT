# TalktoPdfGPT

**A Retrieval-Augmented Generation (RAG) application that lets users upload a PDF and ask questions grounded in its content.**

🔗 **Live Demo:** [Try TalktoPdfGPT](https://talktopdfgpt-ddd53.containers.snapdeploy.app)

TalktoPdfGPT is an AI application built with Python, Google Gemini, and ChromaDB. It processes PDF documents, converts their content into searchable vector representations, retrieves relevant document chunks, and generates answers grounded in the retrieved context.

The application is designed to answer questions using the selected document rather than relying solely on the language model's general knowledge. When relevant information cannot be found, it can report that the information was not found in the provided PDF.

## Features

### 📄 PDF Upload
- Upload PDF documents through the web interface.
- Validate file types and reject missing or empty submissions.
- Enforce a 10 MB upload limit.

### 🔍 Document Processing
- Extract text from PDFs using `pypdf`.
- Split extracted text into manageable chunks.
- Generate embeddings using Google's Gemini embedding model.
- Store document embeddings in ChromaDB for similarity-based retrieval.

### 💬 RAG Question Answering
- Ask questions about the uploaded PDF.
- Retrieve relevant document chunks for each question.
- Generate context-grounded answers using Google Gemini.
- Display source page and chunk references alongside answers.
- Handle questions whose answers are not found in the document.

### 📚 Document Isolation
- Associate retrieval with the active document.
- Restrict retrieval to the selected document to prevent unintended cross-document results.

### 🛡️ Error Handling
- Validate invalid, empty, and oversized uploads.
- Handle ingestion, retrieval, and generation failures.
- Clean up uploaded files when ingestion fails.
- Return appropriate error responses in the Flask application.

### 🎨 User Interface
- Interactive PDF upload and status feedback.
- Chat-style question-and-answer interface.
- Loading indicators during answer generation.
- Clear chat functionality.
- Source references for retrieved document content.
- Responsive layout for smaller screens.

### 🧪 Automated Testing
The Flask application includes a pytest suite covering application setup, upload validation, successful uploads, ingestion failures, and question-answering endpoint validation and failure handling.

**Reported test status:** 11 tests passing.

## Live Demo

**[Open TalktoPdfGPT](https://talktopdfgpt-ddd53.containers.snapdeploy.app)**

The application has been deployed on SnapDeploy and tested with a live PDF upload and question-answering workflow. An unrelated question about Friedrich Nietzsche returned a message indicating that the information was not found in the provided PDF, demonstrating the intended document-grounding behavior for that test.

The free deployment may sleep after 15 minutes of inactivity, so the first request after idle time may take longer to respond.

## How It Works

TalktoPdfGPT follows a Retrieval-Augmented Generation pipeline.

### Document ingestion

1. **PDF upload:** The user uploads a document.
2. **PDF parsing:** `pypdf` extracts the document's text.
3. **Text chunking:** The extracted text is divided into manageable chunks.
4. **Embedding generation:** Gemini converts chunks into vector representations.
5. **Vector storage:** ChromaDB stores the vectors and associated document metadata.

### Question answering

1. **Question input:** The user asks a question about the PDF.
2. **Query embedding:** The question is converted into a vector representation.
3. **Similarity retrieval:** ChromaDB retrieves relevant chunks from the active document.
4. **Context construction:** The retrieved text is provided to the language model.
5. **Answer generation:** Gemini generates an answer based on the retrieved context.
6. **Source attribution:** The application returns page and chunk references where available.

```text
PDF Upload
    |
    v
PDF Parsing (pypdf)
    |
    v
Text Chunking
    |
    v
Gemini Embeddings
    |
    v
ChromaDB Vector Store


User Question
    |
    v
Query Embedding
    |
    v
Relevant Chunk Retrieval
    |
    v
Context-Grounded Gemini Answer
    |
    v
Answer + Source References
```

## Tech Stack

| Component | Technologies |
|---|---|
| Language | Python |
| Original web application | Flask |
| Alternative deployment interface | Gradio |
| AI model and embeddings | Google Gemini |
| GenAI integration | Google GenAI Python SDK |
| Vector database | ChromaDB |
| Text chunking | LangChain Text Splitters |
| PDF processing | pypdf |
| Frontend | HTML, CSS, JavaScript |
| Testing | pytest |
| Configuration | python-dotenv |
| Containerization | Docker |
| Hosting | SnapDeploy |

## Project Structure

```text
TalktoPdfGPT/
├── app.py
├── gradio_app.py
├── pipeline/
│   └── ingest.py
├── ingestion/
│   ├── chunker.py
│   └── pdf_loader.py
├── embeddings/
│   └── embedder.py
├── retrieval/
│   └── retriever.py
├── generation/
│   └── generator.py
├── vectorstore/
│   └── chroma_store.py
├── templates/
│   └── index.html
├── static/
│   ├── style.css
│   └── script.js
├── tests/
│   ├── test_ask.py
│   ├── test_smoke.py
│   └── test_upload.py
├── Dockerfile
├── .dockerignore
├── .gitignore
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

Replace the placeholder with your own Gemini API key. Never commit the `.env` file or expose API credentials publicly.

### 5. Run the application

For the original Flask interface:

```bash
python app.py
```

For the Gradio interface used by the Docker deployment:

```bash
python gradio_app.py
```

The Flask application is typically available at `http://127.0.0.1:5000`. The Gradio application's port is configurable through the `PORT` environment variable and defaults to `7860` when no port is supplied.

## Running Tests

Run the test suite with:

```bash
pytest
```

The existing test suite covers cases including:

- Application setup
- Missing upload files and empty filenames
- Invalid file types
- Oversized PDF uploads
- Successful PDF uploads
- Cleanup after ingestion failures
- Missing questions and document IDs
- Retrieval and generation failures

**Expected result:** 11 passing tests, based on the current reported test status.

## Error Handling

The Flask application defines explicit responses for common failure conditions.

| Situation | HTTP status |
|---|---:|
| Missing uploaded file | 400 |
| Empty filename | 400 |
| Non-PDF file | 400 |
| Missing question | 400 |
| Missing document | 400 |
| File exceeds 10 MB | 413 |
| AI or embedding service unavailable | 503 |
| Retrieval failure | 503 |
| Generation failure | 503 |
| Unexpected server error | 500 |

Uploaded files are also removed when ingestion fails, helping prevent failed uploads from being left behind on disk.

## Source Attribution

When relevant document chunks are retrieved, the application can return source metadata including:

- Page number
- Chunk number

These references help users identify where the retrieved information originated in the uploaded PDF.

## Security and Configuration

Sensitive configuration is supplied through environment variables rather than committed to the repository.

The following should remain excluded from version control:

```text
.env
.venv/
__pycache__/
chroma_db/
data/
```

API credentials should never be committed to GitHub. Production deployments should configure secrets through the hosting provider's environment-variable settings.

### Per-user accounts (optional)

By default the app runs single-tenant (optionally protected by a shared `API_AUTH_TOKEN`). Set the following to give every user a private document library and chat history:

```env
AUTH_ENABLED=true
DATABASE_URL=postgresql://...        # required: stores users and ownership
FLASK_SECRET_KEY=<long random value>  # signs session cookies and API tokens
SESSION_COOKIE_SECURE=true            # when served over HTTPS
AUTH_TOKEN_MAX_AGE_SECONDS=604800     # optional, API token lifetime (default 7 days)
```

- Browser users sign in at `/login`; the session is an HTTP-only, `SameSite=Lax` cookie.
- API clients call `POST /auth/login` (or `/auth/register`) with `{"username", "password"}` and send the returned `token` as `Authorization: Bearer <token>`.
- Every document chunk (Chroma / pgvector metadata) and every `documents` / `conversations` row is tagged with `owner_id`. Listing, querying, previewing, renaming and deleting are scoped to the signed-in user; other users' IDs return `404`, unauthenticated requests return `401`.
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

- Sign-up (`POST /auth/register` with `username`, `email`, `password`) returns `202` and emails a 6-digit code. **No account is created yet**: the details wait in `pending_signups`, so an unverified sign-up never reserves a username or email.
- In the browser, sign-up then moves to a separate **Verify your email** screen (`/verify`) where the code is entered, with "Resend code" and "Change details" (back to the pre-filled sign-up form). The browser's session remembers the pending email, so the page never shows the full address.
- `POST /auth/verify-code` with `{"email": "...", "code": "123456"}` (`email` optional from the browser) creates the account (already verified), signs the user in and returns `201`. Codes are stored only as keyed hashes, expire after 15 minutes and allow 5 attempts.
- `POST /auth/resend-verification` with `{"email": "..."}` emails a new code and voids the old one (60 s cooldown per email; sign-ups and resends share a limit of 5 emails per 10 minutes per IP; same response whether or not a sign-up is pending).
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
- Every Gemini generation call logs its token usage (`gemini_usage operation=... prompt_tokens=... output_tokens=... total_tokens=...`), and non-streaming responses include an `X-Gemini-Tokens` header.
- With `TOKEN_BUDGET_PER_DAY` set, `/ask`, `/ask/stream` and the insights/quiz endpoints return `429` (with `Retry-After`) once a client's tokens for the current UTC day are used up. Usage is charged after each call, so the last request of the day may run slightly over.

### Background PDF ingestion

`POST /upload` queues PDF ingestion and returns `202 Accepted` with a `job_id` and `status_url`, so large or OCR-heavy PDFs no longer block the HTTP request. Poll `GET /jobs/<job_id>` for `status` (`queued`, `processing`, `completed`, or `failed`), `stage`, `progress`, and the resulting `document_id`. The web UI polls automatically, displays live progress, and selects the document when ready.

Without `REDIS_URL`, ingestion runs in an in-process background worker (suitable for a single process). For multi-worker or multi-replica deployments, set `REDIS_URL` and run a dedicated worker alongside the web process:

```bash
python jobs.py
```

The worker consumes queued jobs from Redis; job status is stored in Redis for 7 days (`INGEST_JOB_TTL_SECONDS`). If Redis is unavailable, the app falls back to the in-process worker.

### Persistent PDF storage (optional)

Uploaded PDFs are kept in `PDF_STORAGE_DIR` (default `./data/pdfs`), which is lost when a stateless container restarts. To keep them, point the app at any S3-compatible bucket:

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

### Cloud Sync (Google Drive, Dropbox & Notion)

The **Cloud Sync** panel in the sidebar connects a Google Drive, Dropbox, or Notion account with read-only OAuth access, lets you choose a folder (or Notion page), and imports its PDFs into the existing ingestion pipeline. For Google Drive and Dropbox, only PDF files directly inside the selected folder are processed; subfolders are not traversed. Dropbox folder listings include nested folders with their paths so they can be selected directly. For Notion, the selected page and its nested/child pages are traversed for Notion-hosted PDFs.

Google Cloud setup:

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

Dropbox setup:

1. In the Dropbox App Console, create an app with **Scoped access** and the access type that fits your use case (App folder or Full Dropbox).
2. In the app's **Permissions** tab, enable only:
   - `account_info.read`
   - `files.metadata.read`
   - `files.content.read`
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

Notion setup:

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

Notion limitations (phase one):

- **Notion-hosted PDFs only**: only `pdf` blocks of type `file`, and `file` blocks of type `file` whose filename ends in `.pdf`, are imported.
- **No external links**: external URL PDFs are excluded.
- **No database file properties**: `child_database` blocks and database file properties are ignored.
- **Search may lag**: Notion's Search API is incomplete and eventually consistent, so newly shared pages may take a moment to appear in the page picker.
- **No content checksum**: blocks are versioned by `last_edited_time` (`modified:<timestamp>`). Replacing a file without changing its block's `last_edited_time` may not be detected.
- **One workspace per user**: reconnecting the same workspace keeps synced pages; reconnecting a different workspace revokes the old connection and replaces its synced pages.
- Signed file URLs are never stored and are re-fetched before every download without sending the Notion `Authorization` header to the file host.
- Notion integration is currently verified with mocked HTTP tests only, not yet against the live Notion API.

Generate a Fernet key once with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and keep it secret. If `SYNC_TOKEN_ENCRYPTION_KEY` is omitted, tokens are encrypted with a key derived from `FLASK_SECRET_KEY` and a warning is logged; set an explicit key in production and do not rotate it while connections exist (otherwise users must reconnect). OAuth access and refresh tokens are encrypted at rest and are never returned by the API or written to logs.

Sync behavior:

- OAuth state is single-use, expires after `SYNC_OAUTH_STATE_TTL_SECONDS`, and is bound to the initiating owner. Google requests only `https://www.googleapis.com/auth/drive.readonly`. Dropbox requests offline access with only `account_info.read`, `files.metadata.read`, and `files.content.read`; neither provider requests write access.
- Use the **Cloud Sync** panel to select a provider, connect an account, pick a folder, and click **Sync now**. `POST /sync/sources/<source_id>/run` performs an immediate sync in the request. Multiple connected accounts appear separately by provider and account email.
- Files are tracked by provider file ID. Google Drive uses the MD5 checksum, falling back to modified time/size. Dropbox uses the file revision, falling back to content hash and then modified time/size. Folder and file IDs are stable, so moving or renaming a Dropbox folder or file does not create duplicates; unchanged files are skipped, changed files are re-ingested, and the mapping is updated. Old document versions are left in the library rather than deleted automatically.
- Concurrent syncs for the same source use per-file database claims (`SYNC_CLAIM_TTL_SECONDS`) so a file is not downloaded twice. Transient cloud/download failures are retried (`SYNC_HTTP_ATTEMPTS`, `SYNC_FILE_ATTEMPTS`, `SYNC_RETRY_BACKOFF_SECONDS`), including Dropbox rate-limit responses with `Retry-After`.
- If a user deletes an imported document locally, its sync mapping is cleared and the next sync imports it again if it still exists in the cloud folder. Removing a synced folder or disconnecting the account keeps already imported documents. Disconnecting revokes the provider token when possible and deletes the stored tokens.
- If Google or Dropbox revokes or expires access, the connection is marked `needs_reauth`; use **Reconnect Google Drive** or **Reconnect Dropbox**. Dropbox refresh tokens are used automatically for expired access tokens. A failed sync records counts and the error on the source and its latest run.
- Uploaded PDFs are subject to `SYNC_MAX_FILE_BYTES` (default 10 MB), and downloads are validated as PDFs before ingestion.

Manual Dropbox verification (requires your own Dropbox app and test account; live OAuth is not exercised by the mocked automated tests):

1. Put the Dropbox variables above in `.env` or your process environment, restart the app, and confirm `GET /sync/providers` shows `dropbox` with `"configured": true` and no `missing_configuration` entries.
2. Open **Cloud Sync**, select **Dropbox**, and click **Connect Dropbox**. Sign in and authorize. Confirm you return to the app with a connected Dropbox account and that no tokens appear in the URL, page source, or `/sync/connections` response.
3. Add a small test PDF directly inside a Dropbox folder, choose that folder in the panel, click **Add folder**, then **Sync now**. Confirm the PDF appears in the library and the run reports one import.
4. Click **Sync now** again and confirm the run skips the unchanged file. Replace the PDF's contents in Dropbox, sync again, and confirm the existing mapping updates without creating a duplicate. Rename the file or its parent folder in Dropbox, sync again, and confirm no duplicate is created.
5. Delete the PDF from Dropbox and sync again; already imported library documents should remain. Disconnect the account and confirm the connection is removed, the app displays no tokens, and Dropbox no longer lists the app as connected (also try disconnecting after the access token has expired to verify refresh-before-revoke). For scheduled syncing, run `python -m cloud_sync.worker --once` or the normal worker loop.

For scheduled syncs, run the polling worker (no webhooks):

```bash
python -m cloud_sync.worker --once          # one pass over due sources
python -m cloud_sync.worker                 # loop, polling every SYNC_WORKER_POLL_SECONDS (default 60)
python -m cloud_sync.worker --force --once  # ignore SYNC_INTERVAL_SECONDS for this pass
```

Sources become due after `SYNC_INTERVAL_SECONDS` (default 900). Set `DATABASE_URL` when running the web app and worker as separate processes so they share connections, sources, and run history; without it, Cloud Sync state is process-local memory intended only for local single-process development. Cloud sync tables are created by `init_db()` alongside the existing schema.

Cloud Sync API endpoints (all under `/sync`, protected by `API_AUTH_TOKEN` when configured; the OAuth callback is exempt and secured by single-use state):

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

Sync data is owner-scoped. On `main` without a per-user authentication module, the owner defaults to `local`; a future `auth.current_owner_id()` integration is used when available, and `SYNC_ALLOW_OWNER_OVERRIDE=1` enables an `X-Sync-Owner-Id` header for local testing only. Do not enable the override in production.

## Current Status

### Application Development

- [x] PDF ingestion pipeline
- [x] Text extraction and chunking
- [x] Gemini embedding generation
- [x] ChromaDB vector storage
- [x] Document-specific retrieval
- [x] Gemini answer generation
- [x] Source references
- [x] Interactive question-answering interface
- [x] Upload validation and error handling
- [x] Automated test suite

### Deployment

- [x] Docker configuration
- [x] Public SnapDeploy deployment
- [x] Production environment variables configured
- [x] Live PDF upload tested
- [x] Live question answering tested
- [x] Out-of-document question tested

**Status: Deployed and live-tested.**

## Future Improvements

Potential improvements for future versions include:

- Managed vector database or durable vector-store persistence
- Multi-document management
- Conversation history
- Streaming model responses
- Improved source citation interface
- PDF page previews
- Production monitoring and logging
- Continuous integration and deployment

## Why RAG?

A general-purpose language model can answer questions about text supplied directly in a prompt. Retrieval-Augmented Generation adds an explicit retrieval layer that selects relevant information from a document before the model generates its response.

TalktoPdfGPT uses this architecture to:

- Find relevant sections of an uploaded PDF.
- Restrict retrieval to the selected document.
- Provide retrieved passages as context to Gemini.
- Return source metadata with answers.
- Test how the application responds when information is not found.

This makes document-grounded question answering an explicit part of the application's design.

## Author

**Areeba Ali Siddiqui**

Computer Science student and AI/ML developer.

**Project focus:** Python · RAG · LLMs · Google Gemini · ChromaDB · PDF Processing · AI Engineering
