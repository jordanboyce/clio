"""Snapshots: which files are taken, what they are called, and that the copy is what gets indexed."""

from __future__ import annotations

import hashlib
import re

from conftest import write_config


def _config(tmp_path):
    from clio_research.config import load_config

    return load_config(write_config(tmp_path, "https://clio.example"))


def test_only_approved_file_types_under_the_root_are_taken(tmp_path):
    from clio_research.snapshot import take_snapshot

    config = _config(tmp_path)
    root = config.source_root
    (root / "a.md").write_text("alpha", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "b.TXT").write_text("beta", encoding="utf-8")
    (root / "notes.docx").write_bytes(b"PK")
    (root / ".git").mkdir()
    (root / ".git" / "c.md").write_text("hidden", encoding="utf-8")

    snapshot = take_snapshot(config, tmp_path / "artifacts")
    assert [s.source_id for s in snapshot.sources] == ["local:a.md", "local:sub/b.TXT"]
    assert snapshot.ignored_files == 1
    assert all(s.state == "snapshotted" for s in snapshot.sources)


def test_the_copy_is_what_was_hashed_even_if_the_original_changes_later(tmp_path):
    from clio_research.snapshot import take_snapshot

    config = _config(tmp_path)
    original = config.source_root / "a.md"
    original.write_text("first version", encoding="utf-8")
    snapshot = take_snapshot(config, tmp_path / "artifacts")
    source = snapshot.sources[0]
    original.write_text("edited during the run", encoding="utf-8")

    copy = snapshot.path_of(source)
    assert copy.read_bytes() == b"first version"
    assert source.content_sha256 == hashlib.sha256(b"first version").hexdigest()
    assert source.size == len(b"first version")


def test_the_same_basename_in_two_folders_gets_two_upload_names(tmp_path):
    from clio_research.snapshot import take_snapshot

    config = _config(tmp_path)
    for folder in ("2025", "2026"):
        (config.source_root / folder).mkdir()
        (config.source_root / folder / "Report.md").write_text(folder, encoding="utf-8")
    names = [s.upload_name for s in take_snapshot(config, tmp_path / "artifacts").sources]
    assert len(set(names)) == 2
    assert names[0].startswith("2025__report--") and names[1].startswith("2026__report--")


def test_upload_names_survive_the_servers_own_renaming(tmp_path):
    """Lower-case, a small alphabet, an extension, short: services/safe_names.py leaves such a name alone."""
    from clio_research.snapshot import upload_name_for

    awkward = [
        "local:Chapter 1: Scope?.md",
        "local:CON.txt",
        "local:..hidden/..x.md",
        "local:" + "very-long-folder/" * 20 + "file.pdf",
        "local:Ünïcödé/naïve résumé.txt",
    ]
    names = [upload_name_for(source_id) for source_id in awkward]
    assert len(set(names)) == len(names)
    for name in names:
        assert re.fullmatch(r"[a-z0-9][a-z0-9._-]*--[0-9a-f]{8}\.(md|txt|pdf)", name), name
        assert len(name.encode()) <= 120
        assert ".." not in name
        assert name.split(".")[0].upper() not in {"CON", "PRN", "AUX", "NUL"}
    # Stable: the name depends on the source's identity and nothing else.
    assert upload_name_for(awkward[0]) == names[0]


def test_empty_and_oversize_files_are_recorded_not_dropped(tmp_path):
    from clio_research.config import load_config
    from clio_research.snapshot import take_snapshot

    config = load_config(write_config(tmp_path, "https://clio.example", limits="max_file_mb = 1"))
    (config.source_root / "empty.txt").write_bytes(b"")
    (config.source_root / "huge.txt").write_bytes(b"x" * (1024 * 1024 + 1))
    (config.source_root / "ok.txt").write_text("fine", encoding="utf-8")

    states = {s.source_id: s.state for s in take_snapshot(config, tmp_path / "artifacts").sources}
    assert states == {"local:empty.txt": "empty_local", "local:huge.txt": "rejected_local", "local:ok.txt": "snapshotted"}


def test_the_snapshot_id_names_the_inputs_and_nothing_else(tmp_path):
    from clio_research.snapshot import take_snapshot

    config = _config(tmp_path)
    (config.source_root / "a.md").write_text("alpha", encoding="utf-8")
    first = take_snapshot(config, tmp_path / "artifacts")
    again = take_snapshot(config, tmp_path / "artifacts")
    assert first.snapshot_id == again.snapshot_id
    (config.source_root / "a.md").write_text("alpha, edited", encoding="utf-8")
    assert take_snapshot(config, tmp_path / "artifacts").snapshot_id != first.snapshot_id


def test_a_plan_can_be_made_without_writing_anything(tmp_path):
    from clio_research.snapshot import take_snapshot

    config = _config(tmp_path)
    (config.source_root / "a.md").write_text("alpha", encoding="utf-8")
    snapshot = take_snapshot(config, tmp_path / "artifacts", copy=False)
    assert snapshot.sources[0].content_sha256 == hashlib.sha256(b"alpha").hexdigest()
    assert not (tmp_path / "artifacts").exists()
