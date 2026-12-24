#!/usr/bin/env python
"""Compile a ceiling-gated, zero-reindex ``.clio-pack`` v2 Knowledge Bundle.

Examples:
    # Public-released bundle for the external Research Showcase Portal
    python scripts/export_pack.py "LWRS Plant Optimization" \\
        --ceiling PUBLIC_RELEASED \\
        --version 2.1.0 \\
        --previous ./releases/lwrs-public-v2.0.0.clio-pack \\
        --out ./releases/lwrs-public-v2.1.0.clio-pack

    # Lab-internal bundle including LAB_INTERNAL working reports & notes
    python scripts/export_pack.py "LWRS Plant Optimization" \\
        --ceiling LAB_INTERNAL \\
        --version 2.1.0-internal \\
        --out ./releases/lwrs-internal-v2.1.0.clio-pack

    # Verify an existing .clio-pack's security_attestation.json and file hashes
    python scripts/export_pack.py --verify ./releases/lwrs-public-v2.1.0.clio-pack
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _resolve_collection(name_or_id: str) -> str:
    from services.app_database import app_db

    rows = app_db.get_all_collections()
    by_id = [c for c in rows if c["id"] == name_or_id]
    matches = by_id or [
        c for c in rows if (c.get("name") or "").strip().lower() == name_or_id.strip().lower()
    ]
    if not matches:
        raise SystemExit(f"No collection has the id or name '{name_or_id}'.")
    if len(matches) > 1:
        ids = ", ".join(c["id"] for c in matches)
        raise SystemExit(f"{len(matches)} collections are named '{name_or_id}'. Use an id: {ids}")
    return matches[0]["id"]


def main(argv=None) -> int:
    from services.access_tiers import ACCESS_TIERS
    from services.clio_pack import (
        LeakageCheckFailedError,
        PackExportError,
        export_clio_pack,
        verify_pack_attestation,
    )

    parser = argparse.ArgumentParser(
        description="Export a ceiling-gated, zero-reindex .clio-pack v2 bundle."
    )
    parser.add_argument("collection", nargs="?", help="Collection ID or name")
    parser.add_argument(
        "--ceiling",
        choices=list(ACCESS_TIERS),
        default=None,
        help="REQUIRED maximum access tier permitted in the exported bundle (fail-closed).",
    )
    parser.add_argument("--out", type=Path, default=None, help="Output .clio-pack file path")
    parser.add_argument("--version", dest="bundle_version", default="2.0.0", help="Semantic bundle version")
    parser.add_argument(
        "--previous",
        type=Path,
        default=None,
        help="Previous .clio-pack or manifest.json to compute semantic diff against",
    )
    parser.add_argument("--exported-by", default="cli", help="Actor recorded in manifest & attestation")
    parser.add_argument("--no-sources", action="store_true", help="Exclude source document files from assets/")
    parser.add_argument("--no-previews", action="store_true", help="Skip pre-rendering PDF page previews")
    parser.add_argument(
        "--require-verified-briefs",
        action="store_true",
        help="Only include persona briefs with verification_status=ENGINEER_VERIFIED",
    )
    parser.add_argument(
        "--signing-key-env",
        default="CLIO_PACK_SIGNING_KEY",
        help="Environment variable holding HMAC-SHA256 signing key (default: CLIO_PACK_SIGNING_KEY)",
    )
    parser.add_argument("--key-id", default="default", help="Key identifier stored in security_attestation.json")
    parser.add_argument(
        "--verify",
        type=Path,
        default=None,
        help="Verify an existing .clio-pack archive or unpacked directory and exit",
    )
    parser.add_argument(
        "--require-signed",
        action="store_true",
        help="With --verify, fail unless security_attestation.json has a verified HMAC signature",
    )
    args = parser.parse_args(argv)

    signing_key = os.environ.get(args.signing_key_env) if args.signing_key_env else None

    if args.verify is not None:
        result = verify_pack_attestation(
            args.verify,
            signing_key=signing_key,
            require_signed=args.require_signed,
        )
        print(json.dumps(result, indent=2))
        return 0 if result.get("valid") else 1

    if not args.collection:
        parser.error("collection is required unless --verify is used")
    if not args.ceiling:
        parser.error(
            f"--ceiling is required and must be one of: {', '.join(ACCESS_TIERS)}"
        )

    collection_id = _resolve_collection(args.collection)

    try:
        res = export_clio_pack(
            collection_id,
            ceiling=args.ceiling,
            out_path=args.out,
            bundle_version=args.bundle_version,
            exported_by=args.exported_by,
            include_sources=not args.no_sources,
            render_previews=not args.no_previews,
            previous=args.previous,
            require_verified_briefs=args.require_verified_briefs,
            signing_key=signing_key,
            signing_key_id=args.key_id,
        )
    except LeakageCheckFailedError as exc:
        print(f"LEAKAGE PRE-FLIGHT FAILED: {exc}", file=sys.stderr)
        print(json.dumps({"findings": exc.findings}, indent=2), file=sys.stderr)
        return 3
    except PackExportError as exc:
        print(f"Export failed: {exc}", file=sys.stderr)
        return 1

    from services import audit

    audit.record(
        "collection.clio_pack_export",
        actor=args.exported_by,
        collection_id=collection_id,
        detail={
            "ceiling": args.ceiling,
            "bundle_version": args.bundle_version,
            "counts": res["manifest"]["counts"],
            "out": str(res["pack_path"]),
            "attestation_digest": res["attestation"]["signature"]["canonical_digest_sha256"],
        },
    )

    counts = res["manifest"]["counts"]
    print(
        json.dumps(
            {
                "pack_path": str(res["pack_path"]),
                "filename": res["filename"],
                "ceiling": args.ceiling,
                "bundle_version": args.bundle_version,
                "counts": counts,
                "diff_summary": (res["manifest"].get("diff_from_previous") or {}).get("human_summary"),
                "attestation": {
                    "preflight_status": res["attestation"]["payload"]["preflight"]["status"],
                    "signed": res["attestation"]["signature"]["signed"],
                    "canonical_digest_sha256": res["attestation"]["signature"]["canonical_digest_sha256"],
                },
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
