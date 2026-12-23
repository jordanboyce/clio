#!/usr/bin/env python3
"""Generate an offline CycloneDX 1.5 JSON SBOM for Clio (Python + frontend npm).

Pure Python standard library only — zero network calls or external scanners
required so SBOM generation runs cleanly inside disconnected air-gap enclaves
or CI build pipelines.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*(?:==|>=|<=|~=|!=|>|<)?\s*([A-Za-z0-9_.+-]+)?")


def _parse_python_requirements(req_path: Path) -> List[Dict[str, Any]]:
    components: List[Dict[str, Any]] = []
    if not req_path.exists():
        return components
    seen: set[str] = set()
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http://", "https://")):
            continue
        m = _REQ_LINE.match(line)
        if not m:
            continue
        name = m.group(1)
        version = m.group(2) or "unspecified"
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        purl = f"pkg:pypi/{name}@{version}" if version != "unspecified" else f"pkg:pypi/{name}"
        components.append({
            "type": "library",
            "name": name,
            "version": version,
            "purl": purl,
            "scope": "required",
        })
    return components


def _parse_npm_lockfile(lock_path: Path) -> List[Dict[str, Any]]:
    components: List[Dict[str, Any]] = []
    if not lock_path.exists():
        return components
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return components

    packages = data.get("packages") or {}
    seen: set[tuple[str, str]] = set()
    for pkg_path, info in sorted(packages.items()):
        if not pkg_path or not isinstance(info, dict):
            continue
        if not pkg_path.startswith("node_modules/"):
            continue
        # Extract package name from the last node_modules/ segment
        name = pkg_path.rsplit("node_modules/", 1)[-1]
        version = str(info.get("version") or "unspecified")
        key = (name, version)
        if key in seen:
            continue
        seen.add(key)
        entry: Dict[str, Any] = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": f"pkg:npm/{name}@{version}",
            "scope": "optional" if info.get("dev") else "required",
        }
        if info.get("license"):
            entry["licenses"] = [{"license": {"id": str(info["license"])}}]
        components.append(entry)
    return components


def build_cyclonedx_sbom(repo_root: Path, *, app_version: str = "4.0.0") -> Dict[str, Any]:
    """Build a CycloneDX 1.5 JSON SBOM dictionary for the repository."""
    py_components = _parse_python_requirements(repo_root / "requirements.txt")
    npm_components = _parse_npm_lockfile(repo_root / "frontend" / "package-lock.json")
    all_components = py_components + npm_components

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sbom: Dict[str, Any] = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": [
                {
                    "vendor": "Clio",
                    "name": "clio-offline-sbom-generator",
                    "version": "1.0.0",
                }
            ],
            "component": {
                "type": "application",
                "name": "clio-engineering-evidence-engine",
                "version": app_version,
                "description": "Air-gapped Engineering & Regulatory Evidence Engine",
            },
        },
        "components": all_components,
    }
    return sbom


def write_sbom(repo_root: Path, output_path: Path, *, app_version: str = "4.0.0") -> Dict[str, Any]:
    sbom = build_cyclonedx_sbom(repo_root, app_version=app_version)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(sbom, indent=2, ensure_ascii=False) + "\n"
    output_path.write_text(raw, encoding="utf-8")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return {
        "output": str(output_path),
        "component_count": len(sbom["components"]),
        "sha256": digest,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate offline CycloneDX 1.5 SBOM for Clio.")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=Path, default=Path("dist/airgap/sbom.cdx.json"))
    parser.add_argument("--version", default="4.0.0")
    args = parser.parse_args()
    result = write_sbom(args.repo_root, args.output, app_version=args.version)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
