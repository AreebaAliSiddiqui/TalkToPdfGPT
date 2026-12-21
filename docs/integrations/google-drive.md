# Google Drive

Imports PDFs that sit directly inside a Drive folder you select. Subfolders are not traversed.

## Create the OAuth client

1. In [Google Cloud Console](https://console.cloud.google.com/), select or create a project and enable the **Google Drive API**.
2. Configure the **OAuth consent screen**. While the app is in *Testing*, add your Google accounts under **Test users**.
3. Go to **APIs & Services > Credentials > Create credentials > OAuth client ID** and choose **Web application**.
4. Under **Authorized redirect URIs**, add:
   - `http://localhost:5000/sync/google_drive/callback` (local)
   - `https://talktopdfgpt.duckdns.org/sync/google_drive/callback` (production)
5. Save and copy the client ID and client secret.

## Configure the server

```env
GOOGLE_OAUTH_CLIENT_ID=<client id>
GOOGLE_OAUTH_CLIENT_SECRET=<client secret>
GOOGLE_OAUTH_REDIRECT_URI=https://talktopdfgpt.duckdns.org/sync/google_drive/callback
SYNC_TOKEN_ENCRYPTION_KEY=<Fernet key>
DATABASE_URL=postgresql://...
```

Restart the app after changing the environment. The redirect URI here must equal one registered in step 4.

## Scope

Only `https://www.googleapis.com/auth/drive.readonly`. The app never writes to Drive. This is a restricted scope: to let users outside your test list connect, the OAuth app must pass Google's verification. Until then, only listed test users can authorize.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `redirect_uri_mismatch` | The URI in the server environment does not exactly match a registered one |
| "Access blocked" or "app not verified" | The account is not in the consent screen's test users, or the app is unverified |
| Connection shows `needs_reauth` | Access was revoked or expired; use **Reconnect** |
| File not imported | It is over the size limit, not a valid PDF, or inside a subfolder |
