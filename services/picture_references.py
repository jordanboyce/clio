"""Which pictures in a folder a document points at.

With a vision model set, every picture in an indexed folder used to be sent
to it. In a repository most pictures are icons, launcher images and
assets: on six repositories measured, 48 of 216 were mentioned by any
document. Those 48 are the ones worth a model call, and the sentence that
mentions each one says what the picture is of.

So a folder index asks first. Every prose file in the folder (Markdown,
reStructuredText, HTML and the like) is read for paths that end in a
picture's extension. A picture one of them names is described, with that
line given to the model as context. Any other picture is not sent to the
model: local OCR still reads it if there is an engine, and failing that it
is counted as nothing to index (``picture_unreferenced``).

This applies only where a job says so, through ``using``. A picture someone
uploads by hand carries no hint and is always described, as before.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional

PICTURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"})
PROSE_SUFFIXES = frozenset({
    ".md", ".mdx", ".markdown", ".rst", ".adoc", ".asciidoc", ".org", ".tex", ".txt", ".html", ".htm",
})
# A document longer than this is read only this far: references sit near the
# text they illustrate, and nobody wants a 40 MB HTML export read twice.
MAX_PROSE_BYTES = 2 * 1024 * 1024
CONTEXT_CHARS = 300

_REFERENCE = re.compile(
    r"""(?P<path>[^\s"'()<>\[\]{}|,;=`]+\.(?:png|jpe?g|gif|webp|bmp|tiff?))(?=[\s"'()<>\[\]{}|,;?#`]|$)""",
    re.IGNORECASE,
)
_ELSEWHERE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.IGNORECASE)   # http:, data:, //cdn
_MARKUP = re.compile(r"<[^>]{0,400}>")
_SPACES = re.compile(r"\s+")
_SAID_IN_TAG = re.compile(r"""\b(?:alt|title)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_OPEN_TAG = re.compile(r"<\s*([a-zA-Z][a-zA-Z0-9]*)[^<>]*$")
# A page naming its own icon or stylesheet is not a document talking about a picture.
_HOUSEKEEPING_TAGS = frozenset({"link"})


@dataclass(frozen=True)
class PictureHint:
    """What a folder index knows about one picture before it is read."""

    describe: bool          # a document points at it: worth asking the vision model
    context: str = ""       # the line that points at it, for the model
    source: str = ""        # the document that line is in, relative to the folder


_current: ContextVar[Optional[PictureHint]] = ContextVar("clio_picture_hint", default=None)


def current() -> Optional[PictureHint]:
    """The hint for the picture being read on this thread, or None when no
    job gave one (an upload by hand: describe it)."""
    return _current.get()


@contextmanager
def using(hint: Optional[PictureHint]) -> Iterator[None]:
    """Read a file with ``hint`` in force. None changes nothing."""
    token = _current.set(hint)
    try:
        yield
    finally:
        _current.reset(token)


def is_picture(path) -> bool:
    return Path(str(path)).suffix.lower() in PICTURE_SUFFIXES


def key(path) -> str:
    """One spelling of a path, for looking a picture up."""
    return os.path.normcase(os.path.normpath(str(path)))


def _context(line: str) -> str:
    """What the line says about the picture: its words, and what an <img>
    says in its alt or title, without the markup."""
    said = " ".join(a or b for a, b in _SAID_IN_TAG.findall(line))
    text = _SPACES.sub(" ", f"{said} {_MARKUP.sub(' ', line)}").strip()
    return text[:CONTEXT_CHARS]


def _housekeeping(line: str, at: int) -> bool:
    """Whether the reference at ``at`` sits inside a tag such as <link rel="icon">."""
    tag = _OPEN_TAG.search(line[:at])
    return bool(tag) and tag.group(1).lower() in _HOUSEKEEPING_TAGS


def find_references(root: Path, files: Iterable[str]) -> Dict[str, PictureHint]:
    """``{key(picture path): hint}`` for every picture among ``files`` that a
    prose file among them points at. ``files`` are paths inside ``root``.

    A reference is resolved against the document's own folder, then against
    the top of ``root`` (a site-absolute ``/img/x.png``). Failing both, a
    file name that only one picture in the folder has is taken to mean that
    picture: documentation is often written for where it will be published,
    not where it sits. A name several pictures share is not guessed at.
    """
    root = Path(os.path.normpath(str(root)))
    listed = [Path(str(f)) for f in files]
    pictures = {key(p): p for p in listed if is_picture(p)}
    if not pictures:
        return {}
    by_name: Dict[str, List[str]] = {}
    for picture_key, picture in pictures.items():
        by_name.setdefault(picture.name.lower(), []).append(picture_key)

    found: Dict[str, PictureHint] = {}
    for document in listed:
        if document.suffix.lower() not in PROSE_SUFFIXES:
            continue
        try:
            with open(document, "rb") as handle:
                text = handle.read(MAX_PROSE_BYTES).decode("utf-8", errors="ignore")
        except OSError:
            continue
        if "." not in text:
            continue
        try:
            source = Path(os.path.normpath(str(document))).relative_to(root).as_posix()
        except ValueError:
            source = document.name
        for line in text.splitlines():
            for match in _REFERENCE.finditer(line):
                if _housekeeping(line, match.start()):
                    continue
                target = _resolve(match.group("path"), document.parent, root, pictures, by_name)
                if target is not None and target not in found:
                    found[target] = PictureHint(describe=True, context=_context(line), source=source)
        if len(found) == len(pictures):
            break
    return found


def _resolve(reference: str, folder: Path, root: Path, pictures: Dict[str, Path],
             by_name: Dict[str, List[str]]) -> Optional[str]:
    if _ELSEWHERE.match(reference):
        return None
    reference = reference.replace("\\", "/")
    for base in (folder, root):
        candidate = key(os.path.join(str(base), reference.lstrip("/")))
        if candidate in pictures:
            return candidate
    same_name = by_name.get(reference.rsplit("/", 1)[-1].lower(), [])
    return same_name[0] if len(same_name) == 1 else None


def hints_for(root: Path, queued: Iterable[str], everything: Iterable[str]) -> Dict[str, PictureHint]:
    """A hint for each picture among ``queued``: described if a document
    anywhere in ``everything`` (the whole folder, not only what changed)
    points at it, left out of the model's way otherwise."""
    queued_pictures = [str(f) for f in queued if is_picture(f)]
    if not queued_pictures:
        return {}
    referenced = find_references(root, everything)
    silent = PictureHint(describe=False)
    return {key(p): referenced.get(key(p), silent) for p in queued_pictures}
