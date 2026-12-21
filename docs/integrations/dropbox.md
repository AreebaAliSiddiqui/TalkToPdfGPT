# Dropbox

Imports PDFs from a Dropbox folder you select. Folder listings include nested folders with their paths so you can select them directly.

## Create the app

1. In the [Dropbox App Console](https://www.dropbox.com/developers/apps), click **Create app**, choose **Scoped access**, and pick **App folder** or **Full Dropbox**.
2. On the **Permissions** tab, enable only `account_info.read`, `files.metadata.read` and `files.content.read`, then submit. Do this before authorizing any account, because scopes are fixed into the token.
3. On the **Settings** tab, under **OAuth 2 > Redirect URIs**, add:
   - `http://localhost:5000/sync/dropbox/callback` (local)
   - `https://talktopdfgpt.duckdns.org/sync/dropbox/callback` (production)
4. Copy the **App key** and **App secret**.

## Configure the server

```env
DROPBOX_APP_KEY=<app key>
DROPBOX_APP_SECRET=<app secret>
DROPBOX_REDIRECT_URI=https://talktopdfgpt.duckdns.org/sync/dropbox/callback
SYNC_TOKEN_ENCRYPTION_KEY=<Fernet key>
DATABASE_URL=postgresql://...
```

The older names `DROPBOX_OAUTH_CLIENT_ID`, `DROPBOX_OAUTH_CLIENT_SECRET` and `DROPBOX_OAUTH_REDIRECT_URI` are accepted as fallbacks. Restart the app after changing the environment.

## Behavior

- Offline access is requested, so refresh tokens renew expired access tokens automatically.
- Files are tracked by Dropbox file ID and versioned by file revision (falling back to content hash, then modified time and size). Renaming or moving a file or folder does not create duplicates.
- Rate-limit responses are retried using `Retry-After`.
- Disconnecting revokes the token at Dropbox and deletes it locally.

## Troubleshooting

| Symptom | Cause |
|---|---|
| Redirect URI error on authorize | The URI in the environment does not exactly match one in the app's settings |
| Missing permission errors | Scopes were changed after authorizing; disconnect and reconnect |
| Connection shows `needs_reauth` | Access was revoked or expired; use **Reconnect** |
| A new app only allows a few users | New Dropbox apps start in development status with a user limit until you apply for production |
