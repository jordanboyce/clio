"""One run at a time on a host.

The lock is the operating system's own lock on an open file, held for as long
as the process lives. That choice is the whole design: when the process dies,
however it dies, the OS lets go, so nothing here has to guess whether an old
lock is stale. A lock is never broken for being old. If it is held, some
process holds it.

It guards one state folder on one host. It says nothing to a process on
another machine sharing the same folder over a network: that is not supported.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


class LockHeld(Exception):
    """Another process is using this state folder."""


class RunLock:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._handle = None

    def _note_path(self) -> Path:
        return self.path.with_name(self.path.name + ".info")

    def holder(self) -> Optional[dict]:
        """Who last took the lock. A note for people, never used to decide anything."""
        try:
            return json.loads(self._note_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def acquire(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            note = self.holder() or {}
            who = f" (last taken by process {note['pid']} at {note['since']})" if note else ""
            raise LockHeld(f"another run is using {self.path.parent}{who}") from None
        self._handle = handle
        try:
            self._note_path().write_text(json.dumps({
                "pid": os.getpid(), "since": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }), encoding="utf-8")
        except OSError:
            pass
        return self

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()

    def __enter__(self) -> "RunLock":
        return self.acquire()

    def __exit__(self, kind, error, trace) -> None:
        self.release()
