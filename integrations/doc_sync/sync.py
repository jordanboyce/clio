#!/usr/bin/env python
"""Clio Controlled Document Sync CLI.

Keeps a Clio collection synchronized with a QMS export folder / SMB share,
SharePoint / OneDrive document library, or Confluence space using Clio's
versioned /api/v1 App API. Standard library only.

Examples:
    # QMS export folder / network share (dry-run first)
    python -m integrations.doc_sync.sync folder /mnt/qms-released \
      --clio-url https://clio.corp.internal --collection quality-docs \
      --state-dir ./sync-state --dry-run

    # SharePoint Online document library
    export CLIO_API_KEY=clio_app_...
    export SP_CLIENT_SECRET=...
    python -m integrations.doc_sync.sync sharepoint --drive-id b!... --folder "Controlled/AS9100" \
      --tenant-id ... --client-id ... --clio-url https://clio.corp.internal --collection quality-docs

    # Confluence space
    export CONFLUENCE_TOKEN=...
    python -m integrations.doc_sync.sync confluence --base-url https://wiki.corp.internal \
      --space ENG --clio-url https://clio.corp.internal --collection engineering-runbooks
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from integrations.doc_sync.adapters import (
    ConfluenceAdapter,
    FolderAdapter,
    SharePointAdapter,
    SourceRecord,
    sha256_bytes,
)
from integrations.doc_sync.clio_client import ClioV1Client
from integrations.doc_sync.revisions import detect_supersede_pairs


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_state(path: Path) -> Dict[str, Any]:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema": "clio.doc-sync-state.v1", "records": {}}


def _save_state(path: Path, state: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _append_audit(path: Path, event: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n")


def run_sync(
    *,
    adapter: Any,
    client: Optional[ClioV1Client],
    collection_id: str,
    state_dir: Path,
    dry_run: bool = False,
    wait_jobs: bool = True,
    poll_seconds: float = 0.5,
) -> Dict[str, Any]:
    """Synchronize changed records from ``adapter`` into Clio via ``client``.

    Skips records whose upstream version token or SHA-256 content hash matches
    the local state ledger, uploads new or modified documents, records an
    append-only JSONL audit trail, and reports controlled-document revision
    supersede chains discovered across the synced corpus.
    """
    state_path = state_dir / "state.json"
    audit_path = state_dir / "audit.jsonl"
    state = _load_state(state_path)
    prev_records: Dict[str, Dict[str, Any]] = state.setdefault("records", {})

    discovered: List[SourceRecord] = adapter.list_records()
    uploaded: List[Dict[str, Any]] = []
    skipped = 0
    failed: List[Dict[str, Any]] = []

    for rec in discovered:
        prev = prev_records.get(rec.key)
        if prev and prev.get("version_token") == rec.version_token:
            skipped += 1
            continue

        try:
            content = rec.fetch_bytes()
            digest = sha256_bytes(content)
            if prev and prev.get("sha256") == digest:
                # Version token shifted (e.g. mtime touch) but bytes are identical.
                prev["version_token"] = rec.version_token
                skipped += 1
                continue

            if dry_run:
                uploaded.append({
                    "key": rec.key,
                    "filename": rec.filename,
                    "sha256": digest,
                    "bytes": len(content),
                    "action": "would_upload",
                })
                continue

            if client is None:
                raise RuntimeError("ClioV1Client is required when dry_run=False")

            resp = client.upload_document(collection_id, rec.filename, content)
            job_id = str(resp.get("job_id") or "")
            job_status = str(resp.get("status") or "accepted")
            if wait_jobs and job_id:
                job = client.wait_for_job(job_id, poll_seconds=poll_seconds)
                job_status = str(job.get("status") or "completed")

            entry = {
                "filename": rec.filename,
                "sha256": digest,
                "version_token": rec.version_token,
                "source_url": rec.source_url,
                "job_id": job_id,
                "synced_at": _utc_now(),
            }
            prev_records[rec.key] = entry
            uploaded.append({"key": rec.key, **entry, "status": job_status})
            _append_audit(audit_path, {
                "timestamp": entry["synced_at"],
                "adapter": getattr(adapter, "name", "unknown"),
                "collection_id": collection_id,
                "action": "upload",
                "key": rec.key,
                "filename": rec.filename,
                "sha256": digest,
                "job_id": job_id,
                "status": job_status,
                "source_url": rec.source_url,
            })
        except Exception as exc:  # noqa: BLE001 - continue syncing remaining files
            err = {"key": rec.key, "filename": rec.filename, "error": str(exc)}
            failed.append(err)
            if not dry_run:
                _append_audit(audit_path, {
                    "timestamp": _utc_now(),
                    "adapter": getattr(adapter, "name", "unknown"),
                    "collection_id": collection_id,
                    "action": "upload",
                    "key": rec.key,
                    "filename": rec.filename,
                    "status": "failed",
                    "error": str(exc),
                })

    if not dry_run:
        state["last_run_at"] = _utc_now()
        _save_state(state_path, state)

    supersede_candidates = detect_supersede_pairs(r.filename for r in discovered)
    return {
        "adapter": getattr(adapter, "name", "unknown"),
        "collection_id": collection_id,
        "dry_run": dry_run,
        "discovered": len(discovered),
        "uploaded": len(uploaded),
        "skipped": skipped,
        "failed": len(failed),
        "uploads": uploaded,
        "errors": failed,
        "supersede_candidates": supersede_candidates,
    }


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--clio-url", default=os.environ.get("CLIO_URL", "http://127.0.0.1:8473"))
    parser.add_argument("--api-key", default=os.environ.get("CLIO_API_KEY", ""),
                        help="Registered Clio App API key (/api/v1) or set CLIO_API_KEY")
    parser.add_argument("--collection", required=True, help="Target Clio collection ID")
    parser.add_argument("--state-dir", default="./clio-sync-state", help="Directory for state.json and audit.jsonl")
    parser.add_argument("--ca-bundle", default=os.environ.get("CLIO_CA_BUNDLE", ""), help="Optional private CA .crt file")
    parser.add_argument("--dry-run", action="store_true", help="List files that would sync without uploading")
    parser.add_argument("--no-wait", action="store_true", help="Do not wait for indexing jobs to finish")
    parser.add_argument("--json", action="store_true", help="Print sync summary as JSON")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Synchronize QMS folders, SharePoint, or Confluence into Clio (/api/v1).")
    sub = parser.add_subparsers(dest="source", required=True)

    p_folder = sub.add_parser("folder", help="Sync a QMS export directory or network share")
    p_folder.add_argument("path", help="Local directory or mounted network share")
    p_folder.add_argument("--no-recursive", action="store_true", help="Only scan top-level files")
    _add_common_args(p_folder)

    p_sp = sub.add_parser("sharepoint", help="Sync a SharePoint Online / OneDrive document library via Microsoft Graph")
    p_sp.add_argument("--drive-id", required=True, help="Microsoft Graph Drive ID")
    p_sp.add_argument("--folder", default="", help="Optional folder path inside the drive")
    p_sp.add_argument("--access-token", default=os.environ.get("SP_ACCESS_TOKEN", ""))
    p_sp.add_argument("--tenant-id", default=os.environ.get("SP_TENANT_ID", ""))
    p_sp.add_argument("--client-id", default=os.environ.get("SP_CLIENT_ID", ""))
    p_sp.add_argument("--client-secret", default=os.environ.get("SP_CLIENT_SECRET", ""))
    _add_common_args(p_sp)

    p_conf = sub.add_parser("confluence", help="Sync pages from a Confluence Server/Data Center/Cloud space")
    p_conf.add_argument("--base-url", required=True, help="Confluence base URL (e.g. https://wiki.corp.internal)")
    p_conf.add_argument("--space", required=True, help="Confluence space key (e.g. ENG or QMS)")
    p_conf.add_argument("--bearer-token", default=os.environ.get("CONFLUENCE_TOKEN", ""))
    p_conf.add_argument("--email", default=os.environ.get("CONFLUENCE_EMAIL", ""))
    p_conf.add_argument("--api-token", default=os.environ.get("CONFLUENCE_API_TOKEN", ""))
    _add_common_args(p_conf)

    args = parser.parse_args(argv)
    ca = args.ca_bundle or None

    if args.source == "folder":
        adapter = FolderAdapter(args.path, recursive=not args.no_recursive)
    elif args.source == "sharepoint":
        adapter = SharePointAdapter(
            drive_id=args.drive_id,
            folder_path=args.folder,
            access_token=args.access_token,
            tenant_id=args.tenant_id,
            client_id=args.client_id,
            client_secret=args.client_secret,
            ca_bundle=ca,
        )
    else:
        adapter = ConfluenceAdapter(
            base_url=args.base_url,
            space_key=args.space,
            bearer_token=args.bearer_token,
            email=args.email,
            api_token=args.api_token,
            ca_bundle=ca,
        )

    client: Optional[ClioV1Client] = None
    if not args.dry_run:
        if not args.api_key:
            print("error: pass --api-key or set CLIO_API_KEY (a registered /api/v1 App key with can_write=true)", file=sys.stderr)
            return 2
        client = ClioV1Client(args.clio_url, args.api_key, ca_bundle=ca)

    summary = run_sync(
        adapter=adapter,
        client=client,
        collection_id=args.collection,
        state_dir=Path(args.state_dir),
        dry_run=args.dry_run,
        wait_jobs=not args.no_wait,
    )

    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        tag = "[dry-run] " if summary["dry_run"] else ""
        print(
            f"{tag}Clio doc_sync ({summary['adapter']} -> {summary['collection_id']}): "
            f"{summary['discovered']} discovered, {summary['uploaded']} uploaded, "
            f"{summary['skipped']} unchanged, {summary['failed']} failed"
        )
        if summary["supersede_candidates"]:
            print("\nControlled-document revision chains detected (confirm in Clio -> Sources -> Replaced by):")
            for pair in summary["supersede_candidates"]:
                print(f"  - {pair['older']} (rev {pair['older_rev']})  ->  replaced by  {pair['newer']} (rev {pair['newer_rev']})")
        if summary["errors"]:
            print("\nErrors:", file=sys.stderr)
            for err in summary["errors"]:
                print(f"  - {err['filename']}: {err['error']}", file=sys.stderr)

    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
