#!/usr/bin/env python3
"""Prune old and outdated container image versions from GHCR.

Intended to run inside GitHub Actions (with ``packages: write``) after a
release publish succeeds, or manually with a PAT that has ``read:packages``
and ``delete:packages``.

What is ALWAYS kept:
  1. Every version carrying a moving tag (latest, slim, bge, bge-slim, gpu, bge-gpu).
  2. The newest ``--keep-releases`` (default 5) semver ``X.Y.Z`` releases and
     their corresponding ``X.Y`` minor tags (across all variant suffixes).
  3. Every child manifest/attestation digest referenced by any kept OCI index
     (so multi-arch manifests, SBOMs and provenance attestations stay intact).
  4. Every cosign signature tag (``sha256-<hex>.sig``) for a kept digest.
  5. Any version newer than ``--min-age-hours`` (default 24h) so in-flight
     publishes are never touched.

What is deleted:
  - Older semver releases beyond the newest ``--keep-releases`` (including
    obsolete standalone ``-gpu`` / ``-bge-gpu`` variants from earlier releases).
  - Old ``sha-*`` dispatch test tags older than 7 days.
  - Orphaned ``sha256-*.sig`` signatures whose parent image is not kept.
  - Unreferenced untagged digests older than ``--min-age-hours``.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

MOVING_TAGS = frozenset({"latest", "slim", "bge", "bge-slim", "gpu", "bge-gpu"})
_SEMVER_TAG_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-(?:slim|bge|bge-slim|gpu|bge-gpu))?$"
)
_MINOR_TAG_RE = re.compile(
    r"^v?(\d+)\.(\d+)(?:-(?:slim|bge|bge-slim|gpu|bge-gpu))?$"
)
_COSIGN_SIG_RE = re.compile(r"^sha256-([0-9a-f]{64})\.sig$")
_SHA_TAG_RE = re.compile(r"^sha-[0-9a-f]+(?:-[a-z0-9-]+)?$")


def _parse_iso(ts: str) -> dt.datetime:
    if not ts:
        return dt.datetime.fromtimestamp(0, tz=dt.timezone.utc)
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return dt.datetime.fromisoformat(ts).astimezone(dt.timezone.utc)


def _semver_tuple(tag: str) -> Optional[Tuple[int, int, int]]:
    m = _SEMVER_TAG_RE.match(tag)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _minor_tuple(tag: str) -> Optional[Tuple[int, int]]:
    m = _MINOR_TAG_RE.match(tag)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)))


def plan_pruning(
    versions: List[Dict[str, Any]],
    *,
    keep_releases: int = 5,
    min_age_hours: float = 24.0,
    sha_tag_max_days: float = 7.0,
    now: Optional[dt.datetime] = None,
    child_digests_by_parent: Optional[Dict[str, Set[str]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Split GHCR package versions into ``(keep, delete)`` lists."""
    now = now or dt.datetime.now(tz=dt.timezone.utc)
    min_age_cutoff = now - dt.timedelta(hours=min_age_hours)
    sha_cutoff = now - dt.timedelta(days=sha_tag_max_days)
    child_map = child_digests_by_parent or {}

    # 1. Discover all semver X.Y.Z releases and pick the newest N.
    all_semvers: Set[Tuple[int, int, int]] = set()
    for v in versions:
        tags = (v.get("metadata") or {}).get("container", {}).get("tags") or []
        for t in tags:
            sv = _semver_tuple(t)
            if sv:
                all_semvers.add(sv)
    kept_semvers = set(sorted(all_semvers, reverse=True)[: max(1, keep_releases)])
    kept_minors = {(maj, minor) for (maj, minor, _patch) in kept_semvers}

    # 2. First pass: decide which tagged / recent non-signature versions to keep.
    kept_ids: Set[int] = set()
    kept_digests: Set[str] = set()

    def mark_keep(ver: Dict[str, Any]) -> None:
        vid = ver["id"]
        if vid not in kept_ids:
            kept_ids.add(vid)
            digest = str(ver.get("name") or "")
            if digest:
                kept_digests.add(digest)

    for v in versions:
        tags = (v.get("metadata") or {}).get("container", {}).get("tags") or []
        created = _parse_iso(str(v.get("created_at") or ""))

        # Skip pure cosign signature tags in pass 1 (handled in pass 3).
        if tags and all(_COSIGN_SIG_RE.match(t) for t in tags):
            continue

        # Keep moving tags unconditionally.
        if any(t in MOVING_TAGS for t in tags):
            mark_keep(v)
            continue

        # Keep newest N semver releases and their minor tags.
        if any(_semver_tuple(t) in kept_semvers for t in tags):
            mark_keep(v)
            continue
        if any(_minor_tuple(t) in kept_minors for t in tags):
            mark_keep(v)
            continue

        # Keep recent sha-* test tags (within sha_tag_max_days).
        if tags and all(_SHA_TAG_RE.match(t) for t in tags):
            if created >= sha_cutoff:
                mark_keep(v)
            continue

        # Keep unknown custom tags (e.g. manual release-candidate tags).
        if tags and not any(_semver_tuple(t) or _minor_tuple(t) for t in tags):
            mark_keep(v)
            continue

        # Untagged versions: keep if very recent (within min_age_hours).
        if not tags and created >= min_age_cutoff:
            mark_keep(v)

    # 3. Expand keep set to include all child manifests referenced by kept indices.
    referenced_children: Set[str] = set()
    for digest in list(kept_digests):
        referenced_children.update(child_map.get(digest, ()))
    for v in versions:
        if str(v.get("name") or "") in referenced_children:
            mark_keep(v)

    # 4. Keep cosign signatures whose target image digest is kept (or recent).
    for v in versions:
        tags = (v.get("metadata") or {}).get("container", {}).get("tags") or []
        if not tags or not all(_COSIGN_SIG_RE.match(t) for t in tags):
            continue
        created = _parse_iso(str(v.get("created_at") or ""))
        if created >= min_age_cutoff:
            mark_keep(v)
            continue
        for t in tags:
            m = _COSIGN_SIG_RE.match(t)
            if m and f"sha256:{m.group(1)}" in kept_digests:
                mark_keep(v)
                break

    keep_list = [v for v in versions if v["id"] in kept_ids]
    delete_list = [v for v in versions if v["id"] not in kept_ids]
    return keep_list, delete_list


# ── GitHub Packages & GHCR OCI API helpers ──────────────────────────────────

def _gh_request(url: str, token: str, method: str = "GET") -> Any:
    req = urllib.request.Request(
        url,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "clio-prune-ghcr",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read()
        return json.loads(body.decode("utf-8")) if body else None


def list_package_versions(owner: str, package: str, token: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Return ``(api_base_url, all_versions)`` trying user then org endpoints."""
    encoded = urllib.parse.quote(package, safe="")
    bases = [
        f"https://api.github.com/users/{owner}/packages/container/{encoded}/versions",
        f"https://api.github.com/orgs/{owner}/packages/container/{encoded}/versions",
    ]
    last_err: Optional[Exception] = None
    for base in bases:
        try:
            all_versions: List[Dict[str, Any]] = []
            page = 1
            while True:
                batch = _gh_request(f"{base}?per_page=100&page={page}", token)
                if not batch:
                    break
                all_versions.extend(batch)
                if len(batch) < 100:
                    break
                page += 1
            return base, all_versions
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 404:
                continue
            raise
    raise RuntimeError(f"Could not list GHCR package versions for {owner}/{package}: {last_err}")


def fetch_ghcr_child_digests(owner: str, package: str, digests: Iterable[str], token: str) -> Dict[str, Set[str]]:
    """Query GHCR OCI manifest API to discover child digests for multi-arch/SBOM indices."""
    repo = f"{owner.lower()}/{package.lower()}"
    bearer = base64.b64encode(token.encode("utf-8")).decode("ascii")
    # Exchange GITHUB_TOKEN for a GHCR registry bearer token.
    token_url = f"https://ghcr.io/token?scope=repository:{urllib.parse.quote(repo, safe='/')}:pull"
    try:
        req = urllib.request.Request(token_url, headers={"Authorization": f"Basic {bearer}"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            reg_token = json.loads(resp.read().decode("utf-8")).get("token", "")
    except Exception as e:  # noqa: BLE001
        print(f"Warning: could not get GHCR registry token ({e}); skipping child-digest lookup.", file=sys.stderr)
        return {}

    if not reg_token:
        return {}

    accept = ", ".join([
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ])
    out: Dict[str, Set[str]] = {}
    for digest in digests:
        if not digest.startswith("sha256:"):
            continue
        children: Set[str] = set()
        manifest_url = f"https://ghcr.io/v2/{repo}/manifests/{digest}"
        try:
            req = urllib.request.Request(
                manifest_url,
                headers={"Authorization": f"Bearer {reg_token}", "Accept": accept},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            children.update(
                m["digest"]
                for m in (data.get("manifests") or [])
                if isinstance(m, dict) and m.get("digest")
            )
        except Exception:  # noqa: BLE001
            pass
        # Also protect OCI 1.1 referrers (Cosign v3 bundles, SLSA provenance,
        # and CycloneDX SBOM attestations attached to this digest).
        referrers_url = f"https://ghcr.io/v2/{repo}/referrers/{digest}"
        try:
            req = urllib.request.Request(
                referrers_url,
                headers={
                    "Authorization": f"Bearer {reg_token}",
                    "Accept": "application/vnd.oci.image.index.v1+json",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                ref_data = json.loads(resp.read().decode("utf-8"))
            children.update(
                m["digest"]
                for m in (ref_data.get("manifests") or [])
                if isinstance(m, dict) and m.get("digest")
            )
        except Exception:  # noqa: BLE001
            pass
        if children:
            out[digest] = children
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--owner", required=True, help="GitHub owner (user or org)")
    parser.add_argument("--package", required=True, help="GHCR container package name")
    parser.add_argument("--keep-releases", type=int, default=5, help="Number of newest semver releases to keep (default: 5)")
    parser.add_argument("--min-age-hours", type=float, default=24.0, help="Never prune untagged/sig versions newer than this")
    parser.add_argument("--dry-run", action="store_true", help="Report what would be deleted without deleting")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        print("ERROR: GITHUB_TOKEN or GH_TOKEN environment variable is required.", file=sys.stderr)
        return 1

    base_url, versions = list_package_versions(args.owner, args.package, token)
    print(f"Found {len(versions)} package versions for {args.owner}/{args.package}.")

    # First pass to identify tagged/recent indices whose children must be protected.
    prelim_keep, _ = plan_pruning(
        versions,
        keep_releases=args.keep_releases,
        min_age_hours=args.min_age_hours,
    )
    parent_digests = [str(v.get("name") or "") for v in prelim_keep if str(v.get("name") or "").startswith("sha256:")]
    child_map = fetch_ghcr_child_digests(args.owner, args.package, parent_digests, token)

    keep_list, delete_list = plan_pruning(
        versions,
        keep_releases=args.keep_releases,
        min_age_hours=args.min_age_hours,
        child_digests_by_parent=child_map,
    )
    print(f"Plan: keep {len(keep_list)}, delete {len(delete_list)} (dry_run={args.dry_run}).")

    deleted = 0
    failed = 0
    for v in delete_list:
        vid = v["id"]
        tags = (v.get("metadata") or {}).get("container", {}).get("tags") or []
        label = ", ".join(tags) if tags else f"untagged ({str(v.get('name', ''))[:19]})"
        if args.dry_run:
            print(f"  [dry-run] would delete id={vid}: {label}")
            continue
        try:
            _gh_request(f"{base_url}/{vid}", token, method="DELETE")
            print(f"  deleted id={vid}: {label}")
            deleted += 1
        except Exception as e:  # noqa: BLE001
            print(f"  warning: failed to delete id={vid} ({label}): {e}", file=sys.stderr)
            failed += 1

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write("\n### GHCR Image Cleanup\n")
            fh.write(f"- Package: `{args.owner}/{args.package}`\n")
            fh.write(f"- Kept: **{len(keep_list)}** versions (moving tags + newest {args.keep_releases} releases + attestations/signatures)\n")
            fh.write(f"- Pruned: **{deleted}** old/outdated versions" + (f" ({failed} failed)" if failed else "") + "\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
