# SAPHIRE Desktop Bridge (`clio://`) & SAPHIRE 9 Upgrade Guide

Connects SAPHIRE 8 (MAR-D) and SAPHIRE 9 (SQLite) desktop workflows directly to Clio's Engineering Workbench without browser tab clutter.

## 1. Register the `clio://` Protocol

### Windows (SAPHIRE Desktop — no Administrator privileges required)
```powershell
.\register_clio_protocol.ps1 -ClioUrl "http://127.0.0.1:8473"
```

### Linux (XDG Desktop)
```bash
cp clio-uri.desktop ~/.local/share/applications/
xdg-mime default clio-uri.desktop x-scheme-handler/clio
```

## 2. Deep-Link Format
- **Basic Event:** `clio://pra/<project_id>/event/<basic_event_id>?collection=default`
- **Fault Tree:** `clio://pra/<project_id>/ft/<fault_tree_name>?collection=default`

When invoked, `clio_uri_handler.py` first calls `POST /api/workbench/bridge/focus` to switch an already-open Engineering Workbench tab via WebSocket (`WS /api/workbench/ws`). If no tab is open, it launches the canonical `/workbench/pra/...` route in the default browser.

## 3. SAPHIRE 8 (MAR-D) → SAPHIRE 9 (`.saph` SQLite) Upgrade Continuity
Clio reads both **SAPHIRE 8 MAR-D** archives (`.zip`, `.FTL`, `.BEI`, `.BED`, `.BEA`, `.BEG`, `.BEH`, `.ETL`, `.END`, `.CSD`, `.FTC`) and **SAPHIRE 9 SQLite** project files (`.saph`, plus `.saphire`, `.sqlite`, `.sqlite3`, `.db`) in strict read-only mode (`mode=ro`, `PRAGMA query_only = ON`).

- **Preserved NQA-1 Verification Lineage:** Because `entity_evidence_links` and hash-chained `audit_verifications` key on canonical IDs (`pra:{project_id}:{entity_type}:{native_id}`), upgrading a project from SAPHIRE 8 MAR-D to a SAPHIRE 9 SQLite database with the same `project_id` and basic event names automatically retains all existing `ENGINEER_VERIFIED` links and reviewer sign-offs.
- **Custom SAPHIRE 9 Table Mapping:** If a plant uses a customized SQLite export schema, set `CLIO_SAPHIRE9_SCHEMA_MAP=/path/to/schema_map.json` with a `{"tables": {"basic_events": "...", "fault_trees": "..."}}` map—no Clio code changes required.
