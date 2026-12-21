# Notion

Imports PDFs that are attached to Notion pages you share with the integration. You select a page, and the page and its child pages are scanned.

## Create the integration

1. Open [notion.so/profile/integrations](https://www.notion.so/profile/integrations) and create a **Public** integration (OAuth requires public).
2. Under **Capabilities**, enable **Read content** only. Do not enable insert or update capabilities.
3. Under **OAuth Domain & URIs**, add the redirect URIs:
   - `http://localhost:5000/sync/notion/callback` (local)
   - `https://talktopdfgpt.duckdns.org/sync/notion/callback` (production)
4. Copy the **OAuth client ID** and **OAuth client secret**. Do not use the internal integration secret.

## Configure the server

```env
NOTION_CLIENT_ID=<client id>
NOTION_CLIENT_SECRET=<client secret>
NOTION_REDIRECT_URI=https://talktopdfgpt.duckdns.org/sync/notion/callback
SYNC_TOKEN_ENCRYPTION_KEY=<Fernet key>
DATABASE_URL=postgresql://...
```

Restart the app after changing the environment.

## Share pages with the integration

On Notion's consent screen, select the pages to share. You can also add the integration later from a page's **...** menu under **Connections**. Child pages inherit access.

## What gets imported

- PDFs added with `/pdf` or `/file` and the **Upload file** option (Notion-hosted files).
- Both `pdf` blocks and `file` blocks whose name ends in `.pdf`.

A PDF imported into Notion as a page is converted to text and has no file to download, so it cannot be synced.

## Behavior

- Each block is versioned by its last-edited time (`modified:<timestamp>`). Notion provides no content checksum.
- Signed file URLs are fetched fresh for every download and never stored.
- Refreshing a token rotates both the access and refresh token; refresh is serialized so concurrent syncs cannot invalidate each other.
- Disconnecting revokes both tokens (best effort) and deletes them locally.

## Limitations

| Limitation | Detail |
|---|---|
| Notion-hosted files only | External links and embedded URLs are excluded |
| No database file properties | `child_database` blocks and file columns are ignored |
| Search can lag | Newly shared pages may take a moment to appear in the picker |
| No checksum | Replacing a file without changing its block's last-edited time may not be detected |
| One workspace per user | Reconnecting a different workspace replaces the old connection's sources |

## Troubleshooting

| Symptom | Cause |
|---|---|
| The page is not in the picker | It was not shared during authorization, or Search has not caught up yet. Share it from **Connections** and refresh |
| Sync finds 0 PDFs | The PDF was imported as a page, or was added as a link; re-add it with **Upload file** |
| Redirect error from Notion | The URI in the environment does not exactly match a registered one |
| Connection shows `needs_reauth` | Access was revoked; use **Reconnect** |
