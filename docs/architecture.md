# Architecture

## Overview

```text
                 +--------------------+
Browser / API -> |   Flask app        | -> Gemini (answers, embeddings)
                 |  routes, auth      |
                 +----+----------+----+
                      |          |
              enqueue job     query
                      |          |
              +-------v--+   +---v-----------+
              | Worker   |   | Vector store  |
              | parse,   |-->| Chroma or     |
              | OCR,     |   | pgvector      |
              | embed    |   +---------------+
              +----+-----+
                   |
         +---------v---------+     +--------------------+
         | PostgreSQL        |     | PDF storage        |
         | users, documents, |     | local disk or      |
         | conversations,    |     | S3-compatible      |
         | jobs, cloud sync  |     +--------------------+
         +-------------------+
```

## Ingestion

1. `POST /upload` stores the file, creates a job and returns `202 Accepted` with a `job_id`.
2. A worker parses the PDF with `pypdf` (OCR for scanned pages), splits the text into chunks and requests embeddings from Gemini.
3. Chunks are written to the vector store with metadata: `document_id`, page, chunk number and `owner_id`.
4. The document row is created, and duplicates are detected by content hash (per owner).
5. The UI polls `GET /jobs/<job_id>` and selects the document when the job completes.

ZIP uploads are expanded safely (size limits apply), non-PDF entries are skipped, and each PDF becomes its own job result. Failures are reported per file.

### Job queue modes

| Mode | When | Behavior |
|---|---|---|
| In-process | `REDIS_URL` unset | A background thread in the web process. Simple, but job state is lost on restart. |
| Redis | `REDIS_URL` set | Jobs and status are stored in Redis. Run `python jobs.py` as a dedicated worker. Falls back to in-process if Redis is unreachable. |

## Question answering

1. The question is embedded.
2. The vector store returns the closest chunks, filtered by `document_id` and, when accounts are enabled, `owner_id`.
3. Gemini receives the retrieved context and the selected **answer mode** instruction, and generates an answer. Responses can be streamed (`/ask/stream`).
4. The response includes page and chunk references, which the UI turns into clickable citations.

If the retrieved context does not contain the answer, the model is instructed to say so.

### Answer modes

| Mode | Purpose |
|---|---|
| General | Clear, concise, grounded answers |
| Research Analyst | Methodology, metrics and evidence |
| Legal Reviewer | Clauses, obligations and risks |
| Study Tutor | Step-by-step plain explanations |
| Structured JSON | Valid JSON extracted from the context |

## Ownership model

With `AUTH_ENABLED=true`, every record carries an `owner_id`: documents, chunk metadata, conversations, ingestion jobs, cloud connections, sources and file mappings. Ownership is checked in the route (another user's ID returns `404`) and enforced again as a filter in every vector query. See [Security](security.md).

## Cloud sync

A provider-agnostic engine imports PDFs from connected accounts.

| Concept | Meaning |
|---|---|
| Connection | An authorized account (one per owner and provider), with encrypted tokens |
| Source | A folder (Google Drive, Dropbox) or page (Notion) selected for sync |
| File mapping | Provider file ID, version, and the document it produced |
| Run | One sync pass, with counts and a redacted error if it failed |

Each provider implements one interface: authorization URL, code exchange, token refresh, revocation, source listing, PDF listing and download. The engine handles change detection, duplicate prevention, retries and concurrency claims. See [Cloud sync](cloud-sync.md).

## Data stores

| Store | Used for |
|---|---|
| ChromaDB or pgvector | Chunk embeddings and metadata |
| PostgreSQL | `users`, `pending_signups`, `documents`, `conversations`, `sync_connections`, `sync_sources`, `sync_external_files` and sync runs |
| Local disk or S3-compatible bucket | Original PDFs (page previews, re-download) |
| Redis (optional) | Shared rate limits, job queue and job status |
