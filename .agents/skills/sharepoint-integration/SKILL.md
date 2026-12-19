---
name: sharepoint-integration
description: >-
  Integrating SharePoint Online document libraries and lists with Python,
  Microsoft Graph API, and Power BI. Covers Entra ID authentication options,
  least-privilege Sites.Selected permissions, synced folders, pagination,
  throttling, folder layout, and Power Query performance. Use whenever the user
  asks about SharePoint, OneDrive, biblioteki dokumentów, listy SharePoint,
  Graph API, Entra ID, pobieranie plików z SharePoint, or `pbi sharepoint`.
---

# SharePoint Online Integration

## 1. Choose the Right Access Mode

1. **Locally synced folder (`auth: local_sync` — zero IT setup, active default)** — Sync a SharePoint library **or Microsoft Teams channel Files tab** (*Synchronizuj* / *Dodaj skrót do usługi OneDrive*) on Windows and set `SHAREPOINT_SYNC_DIR` in `.env`. Works even when Entra ID blocks custom app registrations.
2. **Interactive corporate login + Windows DPAPI (`auth: interactive` via `pbi auth login`)** — Opens the official Microsoft 365 browser login window (full SSO/MFA/Conditional Access support) and stores the MSAL token cache **encrypted with Windows DPAPI** (`CryptProtectData`, bound to the current Windows user account, saved outside Git at `%LOCALAPPDATA%\pbi-development\msal_token_cache.dpapi`). Subsequent CLI runs decrypt & silently refresh tokens without re-prompting.
   - Requires `SHAREPOINT_TENANT_ID` and `SHAREPOINT_CLIENT_ID` (Entra ID Public Client app with `http://localhost` redirect URI and delegated scopes `User.Read`, `Files.Read`, `Sites.Read.All`) plus `pip install -e ".[sharepoint]"`.
   - **Enterprise consent note**: Entra ID enforces tenant consent server-side. If your tenant returns `AADSTS65001` (admin consent required), request delegated read approval from IT once — or use `auth: local_sync` in the meantime. Never attempt to bypass tenant consent controls.
3. **Device code (`auth: device_code`)** — Same delegated DPAPI token store, using a browser code flow when localhost redirect is unavailable.
4. **Client credentials (`auth: client_credentials`)** — Unattended app-only auth (`Sites.Selected` least privilege) for server/CI scenarios.

## 2. Recommended SharePoint Folder Convention

Inside each report or BI document library, keep drop zones separate from Power BI inputs:

```text
Shared Documents/
├── 00_inbox/<report>/           # Users or Power Automate drop new source files here
├── 01_archive/<report>/YYYY/MM/ # Immutable timestamped copies of processed files
├── 02_curated_for_pbi/<report>/ # Clean Parquet/XLSX/CSV produced by `pbi run`
└── 99_rejected/<report>/        # Files that failed validation (plus error note)
```

Never let business users edit files directly inside `02_curated_for_pbi/`.

## 3. Microsoft Graph API Notes

- **Site resolution**: `GET /v1.0/sites/{hostname}:/{server-relative-path}` (e.g. `contoso.sharepoint.com:/sites/BI`).
- **Drive lookup**: List `/v1.0/sites/{site-id}/drives` and match by `name` (note: default library display name is `Documents` or localized e.g. `Dokumenty`, while its URL segment is `Shared Documents`).
- **Folder children**: `GET /v1.0/drives/{drive-id}/root:/{path}:/children` — always follow `@odata.nextLink` for pagination.
- **File download**: `GET /v1.0/drives/{drive-id}/items/{item-id}/content` (stream to disk, follow redirects).
- **SharePoint Lists**: `GET /v1.0/sites/{site-id}/lists/{list-id}/items?expand=fields` — watch internal column names vs display names (`field_1`, `_x0020_` encoding).
- **Throttling**: Honor HTTP `429` and `503` with the `Retry-After` header and exponential backoff. Always include a clean `User-Agent` header when making bulk requests.
- **Large files (>4 MB upload)**: Use Graph upload sessions (`createUploadSession`) rather than single `PUT /content`.

## 4. Power BI Direct Connection Pitfall

- In Power Query, prefer **`SharePoint.Contents(pSiteUrl, [ApiVersion = 15])`** over `SharePoint.Files(...)`. `SharePoint.Files` enumerates every file across the entire site (including unrelated libraries and deep folders), causing slow refreshes and gateway timeouts.
- For large datasets or frequent runs, avoid pointing Power BI directly at raw SharePoint Excel files — run `pbi run` to download, clean, validate, and publish Parquet to `02_curated_for_pbi/` (or Azure Storage / Fabric Lakehouse).

## 5. Using This Repo's CLI (SharePoint & Microsoft Teams Files)

- **Browser login + DPAPI token cache (one-time per session/refresh window):**
  - `pbi auth login` (opens Microsoft login window, stores cache in Windows DPAPI; use `--method device_code` as fallback)
  - `pbi auth status` / `pbi auth logout`
- **Discovering SharePoint & Teams sites (Teams channel files live under the Team's SharePoint site `Documents/<ChannelName>`):**
  - `pbi sharepoint sites --search "Finanse"`
  - `pbi sharepoint list --auth interactive --site-url <url> --path "General"`
  - `pbi sharepoint download --auth interactive --site-url <url> --path "General" --pattern "*.xlsx"`
- **Files shared directly with you in OneDrive / Teams chats:**
  - `pbi sharepoint shared --pattern "*.xlsx"`
  - `pbi sharepoint shared --pattern "*.xlsx" --download-to data/01_raw/shared`
- **Locally synced folders (`local_sync` default — no Entra ID setup needed):**
  - `pbi sharepoint list --path 00_inbox/sales`
  - `pbi sharepoint download --path 00_inbox/sales --pattern "*.xlsx" --dest data/01_raw/sales`
