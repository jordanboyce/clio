"""Tests for scripts/prune_ghcr_images.py GHCR retention logic."""

from __future__ import annotations

import datetime as dt

from scripts.prune_ghcr_images import plan_pruning


def _ver(vid: int, digest: str, tags: list[str], days_ago: float = 30.0) -> dict:
    created = (dt.datetime(2026, 12, 10, 0, 0, tzinfo=dt.timezone.utc) - dt.timedelta(days=days_ago)).isoformat()
    return {
        "id": vid,
        "name": digest,
        "created_at": created,
        "metadata": {"container": {"tags": tags}},
    }


def test_prunes_old_releases_orphan_sigs_and_unreferenced_untagged_while_keeping_recent_and_children():
    now = dt.datetime(2026, 12, 10, 0, 0, tzinfo=dt.timezone.utc)
    d_latest = "sha256:" + "a" * 64
    d_latest_child = "sha256:" + "b" * 64
    d_keep_old = "sha256:" + "c" * 64
    d_prune_old = "sha256:" + "d" * 64
    d_orphan_untagged = "sha256:" + "e" * 64
    d_recent_untagged = "sha256:" + "f" * 64

    versions = [
        _ver(1, d_latest, ["1.23.0", "1.23", "latest", "gpu"], days_ago=0.1),
        _ver(2, d_latest_child, [], days_ago=5.0),  # child of d_latest -> MUST KEEP
        _ver(3, "sha256:" + "1" * 64, [f"sha256-{'a' * 64}.sig"], days_ago=5.0),  # sig of d_latest -> MUST KEEP
        _ver(4, d_keep_old, ["1.22.0", "1.22"], days_ago=5.0),
        _ver(5, d_prune_old, ["1.12.1", "1.12-gpu"], days_ago=40.0),  # old release -> DELETE
        _ver(6, "sha256:" + "2" * 64, [f"sha256-{'d' * 64}.sig"], days_ago=40.0),  # orphan sig -> DELETE
        _ver(7, d_orphan_untagged, [], days_ago=10.0),  # unreferenced untagged -> DELETE
        _ver(8, d_recent_untagged, [], days_ago=0.2),  # < 24h untagged -> KEEP
        _ver(9, "sha256:" + "3" * 64, ["sha-deadbeef"], days_ago=20.0),  # old sha test tag -> DELETE
    ]

    keep, delete = plan_pruning(
        versions,
        keep_releases=2,
        min_age_hours=24.0,
        now=now,
        child_digests_by_parent={d_latest: {d_latest_child}},
    )

    keep_ids = {v["id"] for v in keep}
    delete_ids = {v["id"] for v in delete}

    assert keep_ids == {1, 2, 3, 4, 8}
    assert delete_ids == {5, 6, 7, 9}
