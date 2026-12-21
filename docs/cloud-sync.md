# Cloud sync

Cloud sync imports PDFs from a connected account into the normal ingestion pipeline, so they appear in the library like any upload. Access is read-only: sync never edits or deletes anything in the cloud.

| Provider | Selects | Guide |
|---|---|---|
| Google Drive | a folder | [Google Drive](integrations/google-drive.md) |
| Dropbox | a folder | [Dropbox](integrations/dropbox.md) |
| Notion | a page (and its child pages) | [Notion](integrations/notion.md) |

## Using it

1. Open **Cloud Sync** in the sidebar and choose a provider.
2. Click **Connect** and authorize the app.
3. Choose a folder or page and click **Add**.
4. Click **Sync now**, or let the sync worker run it on a schedule.

## Behavior

- **New and changed files.** Files are tracked by provider file ID. Unchanged files are skipped; changed files are re-ingested and their mapping is updated. Old document versions stay in the library.
- **Change detection** depends on the provider: Google Drive uses the MD5 checksum (falling back to modified time and size); Dropbox uses the file revision (then content hash, then modified time and size); Notion uses the block's last-edited time.
- **Duplicates.** The same file is never imported twice for one owner.
- **Concurrency.** Per-file database claims (`SYNC_CLAIM_TTL_SECONDS`) stop concurrent syncs from processing the same file twice.
- **Retries.** Transient provider and download failures are retried with backoff, honoring `Retry-After` on rate limits.
- **Revoked access.** If a provider expires or revokes access, the connection is marked `needs_reauth` and the panel offers **Reconnect**.
- **Failures.** A failed sync records counts and a redacted error on the source and its latest run.
- **Deletions.** Removing a source or disconnecting keeps documents already imported. Deleting an imported document locally clears its mapping, so the next sync re-imports it if it still exists in the cloud.
- **Limits.** Files over `SYNC_MAX_FILE_BYTES` (10 MB by default) are rejected, and downloads must be valid PDFs.

## Scheduled sync

Run the polling worker (webhooks are not used):

```bash
python -m cloud_sync.worker --once          # one pass over due sources
python -m cloud_sync.worker                 # loop, polling every SYNC_WORKER_POLL_SECONDS
python -m cloud_sync.worker --force --once  # ignore SYNC_INTERVAL_SECONDS for this pass
```

Sources become due after `SYNC_INTERVAL_SECONDS` (default 900). When the web app and worker are separate processes, set `DATABASE_URL` so they share state. Without it, sync state lives in process memory and is intended only for local development.

## Redirect URIs

Each provider needs an exact redirect URI registered in its developer console and set in the server environment. The path is `/sync/<provider>/callback`:

| Provider | Local | Production example |
|---|---|---|
| Google Drive | `http://localhost:5000/sync/google_drive/callback` | `https://talktopdfgpt.duckdns.org/sync/google_drive/callback` |
| Dropbox | `http://localhost:5000/sync/dropbox/callback` | `https://talktopdfgpt.duckdns.org/sync/dropbox/callback` |
| Notion | `http://localhost:5000/sync/notion/callback` | `https://talktopdfgpt.duckdns.org/sync/notion/callback` |

The value must match character for character (scheme, host, port, path, no trailing slash). You can register the local and production URIs side by side, but each server uses the one in its own environment.

## Verifying a provider

Live OAuth is not exercised by the automated tests, so check each provider against a developer app and test account:

1. `GET /sync/providers` lists the provider with `"configured": true` and no missing settings.
2. Connect and authorize. No tokens appear in the URL, page source or `/sync/connections` response.
3. Add a folder or page containing a small PDF, click **Sync now**, and confirm one import.
4. Sync again: the file is skipped. Change the file, sync again: it is updated without a duplicate.
5. Delete the file in the cloud and sync: imported documents remain.
6. Disconnect and confirm the connection is removed.

## API

All routes are under `/sync` and follow the app's authentication. The OAuth callback is exempt from login and is secured by single-use state. With `AUTH_ENABLED=true`, every route is scoped to the signed-in user.

| Method | Path | Description |
|---|---|---|
| `GET` | `/sync/providers` | Providers, labels and configuration status |
| `POST` | `/sync/<provider>/connect` | Start OAuth |
| `GET` | `/sync/<provider>/callback` | OAuth callback |
| `GET` | `/sync/connections` | Connected accounts |
| `DELETE` | `/sync/connections/<connection_id>` | Disconnect |
| `GET` | `/sync/connections/<connection_id>/folders` | Folders or pages available to select |
| `POST` | `/sync/connections/<connection_id>/sources` | Add a source: `{"folder_id": "..."}` |
| `GET` | `/sync/sources` | Selected sources |
| `GET` | `/sync/sources/<source_id>` | Source detail: files and recent runs |
| `DELETE` | `/sync/sources/<source_id>` | Remove a source |
| `POST` | `/sync/sources/<source_id>/run` | Sync now |
| `GET` | `/sync/sources/<source_id>/runs` | Run history |
