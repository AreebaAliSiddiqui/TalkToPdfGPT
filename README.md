# TalktoPdfGPT

**Chat with your PDFs. Upload a document (or sync a cloud folder) and get answers grounded in its content, with page-level citations you can verify.**

🔗 **Live demo:** [talktopdfgpt.duckdns.org](https://talktopdfgpt.duckdns.org/)

TalktoPdfGPT is a Retrieval-Augmented Generation (RAG) web app built with Python, Flask, Google Gemini and ChromaDB. It answers only from the document you select, and says so when the answer isn't there instead of guessing.

## What you can do

- **Upload PDFs or ZIP batches.** Scanned PDFs are read with OCR, and large files are processed in the background with live progress.
- **Ask questions and get cited answers.** Every answer links to the source page, and clicking a citation opens that page in the viewer.
- **Keep conversations.** Streaming answers, chat history, insights and quiz generation per document.
- **Choose an answer mode.** General (clear, concise answers), Research Analyst (methodology, metrics and evidence), Legal Reviewer (clauses, obligations and risks), Study Tutor (step-by-step plain explanations) or Structured JSON (valid JSON extracted from the document).
- **Sync from the cloud.** Connect Google Drive, Dropbox or Notion; new and updated PDFs are imported automatically, without duplicates.
- **Use private accounts.** Optional sign-up with email verification gives each user their own library, chats and cloud connections.

## How it works

```text
PDF / ZIP / Cloud sync -> 202 + job_id -> Background worker
                                              |
                          Parse (pypdf / OCR) -> Chunk -> Gemini embeddings -> Vector store

Question -> Embed -> Retrieve chunks (document + owner filter) -> Gemini answer -> Answer + page citations
```

## Engineering highlights

- **Async ingestion queue.** Uploads return `202` with a job ID and never block the request. Jobs run in-process by default, or on a dedicated Redis-backed worker for multi-replica deployments.
- **Multi-user isolation.** Every document, chunk, conversation, job and cloud connection carries an `owner_id`. It is enforced in the API, the database and the vector-store filters, and covered by tests.
- **Cloud sync architecture.** A provider-agnostic sync engine with incremental change detection, duplicate prevention, retries with backoff, and per-file claims so concurrent syncs never process a file twice.
- **OAuth done carefully.** Read-only scopes, single-use state, encrypted tokens at rest, serialized token refresh (Notion rotates both tokens), and tokens never exposed in responses or logs.
- **Grounded answers.** Retrieval is limited to the selected document, every answer carries page citations, and questions the document cannot answer are reported as not found.
- **Operations.** Rate limiting (in-memory or Redis), per-client token budgets, Prometheus metrics, optional Sentry and OpenTelemetry, and a GitHub Actions pipeline that publishes the Docker image.
- **Quality.** 200+ automated tests, and security-sensitive changes (authentication, job and sync ownership) were reviewed before merging.

## Tech stack

| Area | Technologies |
|---|---|
| Backend | Python, Flask, Gradio (single-user alternative) |
| AI | Google Gemini (generation and embeddings), LangChain text splitters |
| Storage | ChromaDB or pgvector, PostgreSQL, optional S3-compatible PDF storage |
| Processing | pypdf, OCR, background job queue (in-process or Redis) |
| Integrations | Google Drive, Dropbox and Notion (OAuth 2.0) |
| Frontend | HTML, CSS, JavaScript |
| DevOps | Docker, GitHub Actions, GHCR, Prometheus |
| Testing | pytest |

## Quick start

```bash
git clone https://github.com/AreebaAliSiddiqui/TalkToPdfGPT.git
cd TalkToPdfGPT
python -m venv .venv
.venv\Scripts\Activate.ps1        # Windows PowerShell (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

Create a `.env` file with your Gemini key (never commit it):

```env
GEMINI_API_KEY=your_gemini_api_key
```

Run the app and open `http://127.0.0.1:5000`:

```bash
python app.py
```

## Configuration

Only `GEMINI_API_KEY` is required. Everything else is optional:

| Feature | Variables |
|---|---|
| Per-user accounts | `AUTH_ENABLED`, `DATABASE_URL`, `FLASK_SECRET_KEY` |
| Email verification | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM` |
| Shared rate limits and multi-worker ingestion | `REDIS_URL` |
| Persistent PDF storage | `STORAGE_BACKEND=s3`, `S3_*` |
| Cloud sync | `SYNC_TOKEN_ENCRYPTION_KEY` plus Google, Dropbox or Notion keys |

See the [configuration reference](docs/configuration.md) for every setting.

## Testing

```bash
pytest
```

The suite mocks external services, so it needs no credentials or network access. It covers uploads and ZIP handling, background jobs, authentication and ownership isolation, retrieval filters, citations and cloud sync for each provider.

## Documentation

- [Getting started](docs/getting-started.md)
- [Architecture](docs/architecture.md)
- [Configuration reference](docs/configuration.md)
- [API reference](docs/api.md)
- [Deployment](docs/deployment.md)
- [Security](docs/security.md)
- [Cloud sync](docs/cloud-sync.md) (Google Drive, Dropbox, Notion)
- [Development](docs/development.md)

## License

Distributed under the MIT License. See [LICENSE](LICENSE) for details.