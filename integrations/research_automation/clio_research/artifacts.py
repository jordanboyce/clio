"""Files on disk that either exist whole or not at all."""

from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any


def make_private_dir(path: Path) -> Path:
    """Create a folder for the owner only, where the OS has such a thing."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError as error:
            # Kept going: the folder may belong to someone else or sit on a mount without modes.
            # But said, because source copies and drafts are about to be written into it.
            logging.getLogger("clio_research").warning(
                "%s could not be made private to its owner (%s); check who can read it", path, type(error).__name__)
    return path


def _temporary(path: Path) -> Path:
    # Kept short: on Windows the whole path counts against a limit of about 260 characters.
    return path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")


def cannot_hold(path: Path) -> bool:
    """True when this system will not take a file written to ``path``. Leaves nothing behind.

    Tried, not worked out: whether a long path is taken depends on the system's
    settings as well as on its length.
    """
    probe = _temporary(path)
    missing = []
    folder = probe.parent
    while not folder.exists() and folder != folder.parent:
        missing.append(folder)
        folder = folder.parent
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
        return False
    except OSError:
        return True
    finally:
        try:
            probe.unlink()
        except OSError:
            pass
        for made in missing:                         # the deepest first
            try:
                made.rmdir()
            except OSError:
                pass


def write_atomic(path: Path, data: bytes) -> Path:
    """Write beside the target, flush to disk, then rename into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary(path)
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def write_json_atomic(path: Path, payload: Any) -> Path:
    return write_atomic(path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
