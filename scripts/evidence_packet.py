#!/usr/bin/env python
"""Build or verify a tamper-evident Clio Audit Evidence Packet.

Examples:
    # Build JSON + Markdown packet from a saved Q&A JSON file:
    python scripts/evidence_packet.py build input.json --out packet.json --md packet.md

    # Verify a previously exported packet (checks SHA-256 seal + reruns answer_check):
    python scripts/evidence_packet.py verify packet.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from services.evidence_packet import build_packet, render_markdown, verify_packet


def _cmd_build(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    packet = build_packet(
        question=data.get("question", ""),
        answer=data.get("answer", data.get("content", "")),
        sources=data.get("sources") or [],
        collection=args.collection or data.get("collection", ""),
        provider=data.get("provider", ""),
        model=data.get("model", ""),
        answer_checks=data.get("answer_checks"),
        uncited_claims=data.get("uncited_claims"),
        deployment_profile=data.get("deployment_profile", ""),
        clio_version=data.get("clio_version", ""),
        exported_by=args.exported_by or data.get("exported_by", ""),
    )

    json_text = json.dumps(packet, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        Path(args.out).write_text(json_text, encoding="utf-8")
        print(f"Wrote JSON packet: {args.out}")
        print(f"SHA-256 digest:    {packet['integrity']['digest']}")
    else:
        print(json_text, end="")

    if args.md:
        Path(args.md).write_text(render_markdown(packet), encoding="utf-8")
        print(f"Wrote Markdown:    {args.md}")

    verdict = packet["payload"]["verification"]["verdict"]
    print(f"Verdict:           {verdict}", file=sys.stderr if not args.out else sys.stdout)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    packet = json.loads(Path(args.packet).read_text(encoding="utf-8"))
    result = verify_packet(packet)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        if result["valid"]:
            print(f"VALID   SHA-256 seal intact ({result['digest']})")
            print(f"        Exported: {result.get('exported_at')} | Verdict: {result.get('verdict')}")
            cited_issues = len(result.get("rechecked_answer_checks") or [])
            uncited_issues = len(result.get("rechecked_uncited_claims") or [])
            print(f"        Live re-check: {cited_issues} cited issue(s), {uncited_issues} uncited issue(s)")
        else:
            print(f"INVALID {result.get('reason')}")
            if result.get("expected"):
                print(f"        Expected: {result['expected']}")
                print(f"        Actual:   {result['actual']}")
    return 0 if result["valid"] else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build or verify a tamper-evident Clio Audit Evidence Packet.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Create a sealed Evidence Packet from a Q&A JSON file")
    p_build.add_argument("input", help="Path to JSON with question, answer, and sources")
    p_build.add_argument("--out", help="Output path for sealed JSON packet (defaults to stdout)")
    p_build.add_argument("--md", help="Optional output path for audit-ready Markdown rendering")
    p_build.add_argument("--collection", default="", help="Override collection name")
    p_build.add_argument("--exported-by", default="", help="Reviewer/operator name for metadata")
    p_build.set_defaults(func=_cmd_build)

    p_verify = sub.add_parser("verify", help="Verify a sealed Evidence Packet's SHA-256 digest and re-check citations")
    p_verify.add_argument("packet", help="Path to sealed Evidence Packet JSON")
    p_verify.add_argument("--json", action="store_true", help="Print verification result as JSON")
    p_verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
