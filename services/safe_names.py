"""File names that are safe to store, and the one way a stored name becomes a path.

A source's file lives in its collection's documents folder under the name on
its row. Two things could take it out of that folder. An uploaded name was
only cleaned of ``/``, ``\\`` and a leading ``..``, so on a Windows server
``Q:notes.txt`` was written to drive Q and ``CON.txt`` named a device. And a
row's name was joined to the folder as it stood, so a collection bundle whose
database said ``filename = /app/.env`` made the download route serve that file
and the delete route remove it.

``safe_upload_name`` is for names arriving from outside. ``stored_path`` is for
every place that turns a row's name into a path: whatever the row says, the
result is inside the folder.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

# One path component may be 255 bytes on most filesystems (143 on eCryptfs).
# Staging and a counter suffix need a little room beside the name.
MAX_NAME_BYTES = 200

_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                     *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_WINDOWS_FORBIDDEN = re.compile(r'[<>:"|?*]')


def _shorten(name: str) -> str:
    """At most MAX_NAME_BYTES, keeping the extension.

    A cut name carries a few characters of the whole name's hash, so two long
    names that differ only past the cut do not become one file, where the
    second would silently replace the first.
    """
    if len(name.encode("utf-8")) <= MAX_NAME_BYTES:
        return name
    suffix = "".join(PurePosixPath(name).suffixes[-1:])
    if len(suffix.encode("utf-8")) > 20:
        suffix = ""
    mark = "~" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    room = MAX_NAME_BYTES - len(suffix.encode("utf-8")) - len(mark)
    stem = name[: len(name) - len(suffix)] if suffix else name
    stem = stem.encode("utf-8")[:room].decode("utf-8", errors="ignore").rstrip(" .")
    return f"{stem}{mark}{suffix}"


def safe_upload_name(raw: str, *, windows: bool | None = None) -> str:
    """The name an uploaded file is stored under. Raises ValueError when nothing usable is left.

    A folder upload's relative path is flattened (``src/utils/a.py`` becomes
    ``src_utils_a.py``), as it always was. What Windows cannot store, or would
    read as a drive or a device, is replaced only on a Windows server: on
    Linux ``Chapter 1: Scope?.md`` is an ordinary name and is kept.
    """
    windows = (os.name == "nt") if windows is None else windows
    name = (raw or "").replace("\\", "/").lstrip("/").replace("/", "_")
    name = "".join("_" if ord(ch) < 32 or ord(ch) == 127 else ch for ch in name)
    if name in ("..", ".") or name.startswith(".."):
        name = name.replace("..", "_")
    if PureWindowsPath(name).drive:
        # Neutralize drive prefixes like "U:" or "Q:notes.txt" on every OS so
        # stored_name() (which parses PureWindowsPath) never rejects or alters
        # an accepted upload name. Ordinary colons ("Chapter 1: Scope?.md")
        # have no drive prefix and stay untouched on POSIX.
        name = name[0] + "_" + name[2:]
    if windows:
        name = _WINDOWS_FORBIDDEN.sub("_", name).rstrip(" .")
        if name.split(".")[0].strip().upper() in _WINDOWS_RESERVED:
            name = "_" + name
    name = _shorten(name).strip()
    if not name or name in (".", ".."):
        raise ValueError("The file has no usable name.")
    # Final invariant: any returned name must resolve cleanly through stored_name().
    stored_name(name)
    return name


def stored_name(filename: str) -> str:
    """The last component of a name from a row, read as either kind of path.

    ``C:\\secret\\a.txt``, ``/etc/a.txt`` and ``../../a.txt`` all give
    ``a.txt``. Raises ValueError when no component is left.
    """
    text = str(filename or "")
    name = PurePosixPath(PureWindowsPath(text).name).name
    if not name or name in (".", ".."):
        raise ValueError(f"'{text}' is not a file name.")
    return name


def stored_path(documents_dir: Path, filename: str) -> Path:
    """Where a source's stored file is: always directly inside ``documents_dir``.

    A row's name is used as it is when it is a plain name, which every name
    Clio writes is. Anything else (an absolute path, a drive, ``..``) is cut
    down to its last component, so the path points at a file that is not
    there and the caller answers as for any missing file. Raises ValueError
    when the name has no component to use.
    """
    documents_dir = Path(documents_dir)
    candidate = documents_dir / stored_name(filename)
    if candidate.parent != documents_dir:
        raise ValueError(f"'{filename}' is not a file name.")
    return candidate
