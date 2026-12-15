# Clio Controlled Document Sync (`integrations/doc_sync`)

A standalone, **standard-library-only** Day-2 sync worker that keeps Clio
collections current with your organization's real system of record — **QMS
export drops / SMB shares** (MasterControl, Windchill, Arena, Enovia),
**SharePoint / OneDrive document libraries**, or **Confluence spaces** —
without expanding core Clio's attack surface or dependency footprint.

## Why it lives outside the core container

Core Clio intentionally stays a single process with a small, auditable
authorization surface. Putting external OAuth/Graph/Confluence credentials in
an opt-in worker that talks to Clio **only over `/api/v1`** with a
collection-scoped, write-enabled App API key means:

- A compromised sync job can only touch its allowlisted collection — never the
  admin API, other collections, or `/mcp`.
- Core Clio stays 100% air-gappable and requires zero third-party SaaS SDKs.
- Every upload is hashed (`SHA-256`), deduplicated against `state.json`, and
  recorded in an append-only `audit.jsonl` log.
- Controlled-document revision chains (`QP-8.7 rev C` → `rev D`,
  `WI-2140_RevF` → `RevG`, `Policy_v1.2` → `v1.3`) are flagged automatically so
  quality/document control can confirm `Replaced by` marks in Clio.

## 1. Issue a collection-scoped App key in Clio

In Clio, open **Admin → Registered apps** (or see [docs/APP_API.md](../../docs/APP_API.md))
and register an app such as `qms-doc-sync` with:
- `collections`: `["<target-collection-id>"]`
- `can_write`: `true`
- `expires_in_days`: `90` (or your policy maximum)

Export the key in the environment (never pass secrets on the command line in
shared shells):

```bash
export CLIO_URL=https://clio.corp.internal
export CLIO_API_KEY=clio_app_...
export CLIO_CA_BUNDLE=/etc/ssl/certs/corp-root.crt   # optional private CA
```

## 2. Run a dry-run, then schedule

### QMS export folder / SMB shared drive
```bash
python -m integrations.doc_sync.sync folder /mnt/qms-released \
  --collection as9100-controlled --state-dir /var/lib/clio-sync/as9100 --dry-run

python -m integrations.doc_sync.sync folder /mnt/qms-released \
  --collection as9100-controlled --state-dir /var/lib/clio-sync/as9100
```

### SharePoint Online / OneDrive (Microsoft Graph)
```bash
export SP_TENANT_ID=...
export SP_CLIENT_ID=...
export SP_CLIENT_SECRET=...

python -m integrations.doc_sync.sync sharepoint \
  --drive-id "b!..." --folder "Quality/Controlled" \
  --collection as9100-controlled --state-dir /var/lib/clio-sync/sharepoint
```

### Confluence Server / Data Center / Cloud
```bash
export CONFLUENCE_TOKEN=...   # PAT for Server/DC (or CONFLUENCE_EMAIL + CONFLUENCE_API_TOKEN for Cloud)

python -m integrations.doc_sync.sync confluence \
  --base-url https://wiki.corp.internal --space QMS \
  --collection quality-wiki --state-dir /var/lib/clio-sync/confluence
```

Run on a schedule via `cron`, `systemd` timer, Windows Task Scheduler, or
Apache Airflow. Unchanged files are skipped locally via `state.json`.

## Running the tests

```bash
python -m pytest integrations/doc_sync/tests -v
```
