"""Take the approved files as they are now, and name them for Clio.

A run indexes the copy made here, never the original, so a file edited while
the run is under way cannot change what was hashed and uploaded.

Three identities are made here and kept apart (docs/RESEARCH_AUTOMATION.md,
section 4.2): ``source_id`` is where the file is, ``content_sha256`` is what it
holds, and ``upload_name`` is what Clio is told to call it. The upload name
depends on the source's identity only, so a changed file replaces its own
earlier version and nothing else.
"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from clio_research.artifacts import make_private_dir
from clio_research.config import Config

SOURCE_PREFIX = "local:"
MAX_UPLOAD_NAME_BYTES = 120  # Clio cuts names over 200 bytes (services/safe_names.py)
_TAG_HEX = 8
_COPY_CHUNK = 1 << 16
_NOT_SAFE = re.compile(r"[^a-z0-9._-]")
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                     *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

SNAPSHOTTED = "snapshotted"
EMPTY_LOCAL = "empty_local"
REJECTED_LOCAL = "rejected_local"


@dataclass(frozen=True)
class SourceFile:
    source_id: str
    upload_name: str
    size: int
    content_sha256: Optional[str]
    state: str
    reason: Optional[str] = None


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    sources: tuple[SourceFile, ...]
    ignored_files: int
    snapshots_dir: Path
    unlisted_folders: int = 0              # folders under the root that could not be listed
    clashing_names: tuple[str, ...] = ()   # source ids that more than one file would have

    def path_of(self, source: SourceFile) -> Path:
        return stored_path(self.snapshots_dir, source.content_sha256 or "")

    def manifest(self) -> dict:
        return {
            "schema_version": 1,
            "snapshot_id": self.snapshot_id,
            "ignored_files": self.ignored_files,
            "sources": [
                {"source_id": s.source_id, "upload_name": s.upload_name, "size": s.size,
                 "content_sha256": s.content_sha256, "state": s.state, "reason": s.reason}
                for s in self.sources
            ],
        }


def stored_path(snapshots_dir: Path, content_sha256: str) -> Path:
    return snapshots_dir / content_sha256[:2] / content_sha256


def upload_name_for(source_id: str) -> str:
    """The filename Clio is given for this source: lower-case, a small alphabet,
    short, and unique to the source's identity. Clio's own renaming leaves such
    a name unchanged on a Linux or a Windows server."""
    relative = source_id.split(":", 1)[1]
    suffix = PurePosixPath(relative).suffix.lower()
    if _NOT_SAFE.search(suffix):
        suffix = ""
    stem = relative[: len(relative) - len(suffix)] if suffix else relative
    slug = _NOT_SAFE.sub("-", stem.lower().replace("/", "__"))
    slug = re.sub(r"\.{2,}", ".", slug).strip(".-_") or "source"
    tag = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:_TAG_HEX]
    room = MAX_UPLOAD_NAME_BYTES - len(suffix) - len(tag) - 2 - 2  # "--", and "f-" below
    slug = slug[:room].rstrip(".-_") or "source"
    if slug.split(".")[0].upper() in _WINDOWS_RESERVED:
        slug = "f-" + slug
    return f"{slug}--{tag}{suffix}"


def _copy_and_hash(original: Path, snapshots_dir: Optional[Path]) -> tuple[str, int]:
    """Hash a file, and when ``snapshots_dir`` is given keep the bytes that were hashed."""
    hasher = hashlib.sha256()
    size = 0
    temporary = None
    if snapshots_dir is not None:
        make_private_dir(snapshots_dir)
        temporary = snapshots_dir / f".incoming-{uuid.uuid4().hex}"
    try:
        with open(original, "rb") as reader:
            writer = open(temporary, "wb") if temporary is not None else None
            try:
                for chunk in iter(lambda: reader.read(_COPY_CHUNK), b""):
                    hasher.update(chunk)
                    size += len(chunk)
                    if writer is not None:
                        writer.write(chunk)
                if writer is not None:
                    writer.flush()
                    os.fsync(writer.fileno())
            finally:
                if writer is not None:
                    writer.close()
        digest = hasher.hexdigest()
        if temporary is not None and snapshots_dir is not None:
            final = stored_path(snapshots_dir, digest)
            final.parent.mkdir(parents=True, exist_ok=True)
            if final.exists():
                temporary.unlink()
            else:
                os.replace(temporary, final)
        return digest, size
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def take_snapshot(config: Config, artifacts_dir: Path, *, copy: bool = True) -> Snapshot:
    """Walk the source folder in a fixed order. With ``copy=False`` nothing is written."""
    root = config.source_root
    snapshots_dir = Path(artifacts_dir) / "snapshots"
    sources: list[SourceFile] = []
    ignored = 0
    unlisted: list[OSError] = []
    for folder, folders, files in os.walk(root, followlinks=False, onerror=unlisted.append):
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        for name in sorted(files):
            original = Path(folder) / name
            if name.startswith("."):
                continue
            if original.suffix.lower() not in config.extensions:
                ignored += 1
                continue
            relative = unicodedata.normalize("NFC", original.relative_to(root).as_posix())
            source_id = SOURCE_PREFIX + relative
            upload_name = upload_name_for(source_id)

            def rejected(reason: str, size: int = 0) -> SourceFile:
                return SourceFile(source_id, upload_name, size, None, REJECTED_LOCAL, reason)

            try:
                resolved = original.resolve(strict=True)
                if root not in resolved.parents or not resolved.is_file():
                    sources.append(rejected("it is a link to somewhere outside the source folder"))
                    continue
                size = resolved.stat().st_size
            except OSError as error:
                sources.append(rejected(f"it could not be read ({type(error).__name__})"))
                continue
            if size == 0:
                sources.append(SourceFile(source_id, upload_name, 0, None, EMPTY_LOCAL, "it is empty"))
                continue
            if size > config.max_file_bytes:
                sources.append(rejected("it is larger than limits.max_file_mb allows", size))
                continue
            try:
                digest, copied = _copy_and_hash(resolved, snapshots_dir if copy else None)
            except OSError as error:
                sources.append(rejected(f"it could not be read ({type(error).__name__})", size))
                continue
            if copied == 0:  # emptied between the size check and the copy
                sources.append(SourceFile(source_id, upload_name, 0, None, EMPTY_LOCAL, "it is empty"))
                continue
            sources.append(SourceFile(source_id, upload_name, copied, digest, SNAPSHOTTED))

    sources.sort(key=lambda s: s.source_id)
    seen: set[str] = set()
    clashing = sorted({s.source_id for s in sources if s.source_id in seen or seen.add(s.source_id)})
    lines = "\n".join(f"{s.source_id}\t{s.content_sha256 or '-'}\t{s.size}" for s in sources)
    snapshot_id = hashlib.sha256(lines.encode("utf-8")).hexdigest()
    return Snapshot(snapshot_id, tuple(sources), ignored, snapshots_dir, len(unlisted), tuple(clashing))
