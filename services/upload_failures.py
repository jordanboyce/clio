"""Why a file could not be added, and what to do about it (work order D1).

Every upload path reports a failed file as ``{filename, reason, fix}``: the
reason in plain words, the fix as the next step a person can take. The raw
error stays in the server log (and in ``error`` for older clients); it can
name a path or a library's internals, and says nothing a person can act on.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional


class DuplicateSource(ValueError):
    """A file whose bytes are already a source in the collection, under another name.

    A source's id is the hash of its bytes, so one collection holds each file
    once. Adding the same bytes under a second name used to rename the source
    without a word: the first name vanished from the list, its file stayed on
    disk with no row pointing at it, and deleting the source left that file
    behind. The first name is kept now, and the person is told.
    """

    def __init__(self, filename: str, same_as: Optional[str]):
        # ``same_as`` is None when the source it matches is held for review:
        # that one looks absent to everyone but a reviewer, name included.
        self.filename = filename
        self.same_as = same_as
        self.where = f"'{same_as}', which is" if same_as else "a source that is"
        super().__init__(f"{filename} is identical to {self.where} already in this collection.")


class NothingToIndex(ValueError):
    """A file that was read without trouble and holds nothing to search.

    An icon, an empty ``__init__.py``, a page of markup with no words. In a
    folder or a repository these are most of what does not get indexed, and
    none of them is a failure: nothing went wrong and nothing can be retried.
    A job counts them apart from its failures (``nothing_to_index`` in its
    result) and names them by ``kind``.
    """

    def __init__(self, message: str, kind: str = "no_text"):
        super().__init__(message)
        self.kind = kind if kind in NOTHING_TO_INDEX else "no_text"


class VisionUnavailable(Exception):
    """A picture that was not described because the vision model could not be used.

    Not the picture's fault and not nothing to index: someone chose a vision
    model so that pictures would be described, and it refused the key or did
    not answer. Every picture in a job fails the same way, so the reason has
    to name the model, not the file.
    """

    def __init__(self, message: str, refused_key: bool = False):
        super().__init__(message)
        self.refused_key = refused_key


VISION_REFUSED_REASON = "A vision model is set up to describe pictures, and it refused this server's key."
VISION_DOWN_REASON = "A vision model is set up to describe pictures, and it could not be reached."


# kind -> (what a group of them is called, the reason, the next step)
NOTHING_TO_INDEX = {
    "picture": (
        "pictures with no text",
        "It is a picture with no text in it to read.",
        "Nothing to do. To have pictures described so they can be found, choose a vision model "
        "in Settings, Features.",
    ),
    "picture_unreferenced": (
        "pictures no document points at",
        "It is a picture that no document in the folder points at, so the vision model was not asked.",
        "Nothing to do. To have it described, add it by hand.",
    ),
    "picture_unread": (
        "pictures this server cannot read",
        "It is a picture, and this server is not set up to read pictures.",
        "Turn on OCR in Settings, Features, or choose a vision model there, then add it again.",
    ),
    "empty": (
        "empty files",
        "It is empty.",
        "Nothing to do: there is nothing in it to search.",
    ),
    "no_text": (
        "files with no text",
        "No text was found in it, so there is nothing to search.",
        "Check that the file is not empty. A scanned page or a picture needs OCR, "
        "which is turned on in Settings, Features.",
    ),
}


def nothing_label(kind: str) -> str:
    """What a group of such files is called: "pictures with no text"."""
    return NOTHING_TO_INDEX.get(kind, NOTHING_TO_INDEX["no_text"])[0]


def explain(filename: str, error: BaseException | str) -> Dict[str, str]:
    """``{filename, reason, fix}`` for one failed file."""
    reason, fix = _classify(error, filename)
    return {"filename": filename, "reason": reason, "fix": fix}


GENERIC_REASON = "It could not be indexed."


def callers_problem(error: BaseException | str, filename: Optional[str] = None) -> bool:
    """Whether the failure is about the file or the request, not about the server.

    An empty file, a damaged one or a name too long to store is the caller's
    to put right, and answers 422. Only a failure nobody can name, or a model
    that is out of reach, is the server's (500).
    """
    reason, _ = _classify(error, filename)
    return reason not in (GENERIC_REASON, MODEL_REASON, VISION_REFUSED_REASON, VISION_DOWN_REASON)


def retryable(error: BaseException | str) -> bool:
    """False for a refusal the same file meets again: blocked, or rejected by policy."""
    from services.content_policy import BlockedContentError, ContentRejectedError
    return not isinstance(error, (BlockedContentError, ContentRejectedError, DuplicateSource, NothingToIndex))


def _without_names(text: str, error: BaseException | str, filename: Optional[str]) -> str:
    """The error's text with the file's own name taken out.

    The reason is read from words in the message, and the message quotes the
    file: a screenshot called ``hub-blocked.png`` was reported as refused by
    the content rules, and ``password-policy.docx`` would be called
    protected. What a file is called says nothing about why it failed.
    """
    names = set()
    for raw in (filename, getattr(error, "filename", None), getattr(error, "filename2", None)):
        if isinstance(raw, (str, Path)) and str(raw):
            names.add(str(raw).lower())
            names.add(Path(str(raw)).name.lower())
    for name in sorted(names, key=len, reverse=True):
        if len(name) >= 3:
            text = text.replace(name, " ")
    return text


def _classify(error: BaseException | str, filename: Optional[str] = None) -> tuple:
    name = type(error).__name__ if isinstance(error, BaseException) else ""
    text = _without_names(str(error or "").lower(), error, filename)
    errno_ = getattr(error, "errno", None)

    if isinstance(error, NothingToIndex):
        return NOTHING_TO_INDEX[error.kind][1:]
    if isinstance(error, VisionUnavailable):
        if error.refused_key:
            return (VISION_REFUSED_REASON,
                    "Check the vision model's key in Settings, Features, then retry. "
                    "To leave pictures out instead, turn the vision model off there.")
        return (VISION_DOWN_REASON,
                "Check the vision model in Settings, Features, and that this server can reach it, "
                "then retry.")
    if isinstance(error, DuplicateSource):
        return (f"It is identical to {error.where} already in this collection.",
                "Nothing to do: it does not need adding twice.")

    # ENAMETOOLONG (36 on Linux, 63 on macOS), or Windows' path limit.
    if errno_ in (36, 63) or "file name too long" in text or "filename too long" in text             or (name == "FileNotFoundError" and len(str(getattr(error, "filename", "") or "")) > 255):
        return ("Its name is too long for this server to store.",
                "Shorten the file's name, then add it again.")

    if "audio transcription requires" in text or "audio extras" in text:
        return ("This install cannot transcribe recordings.",
                "Use the full image rather than the slim one, or add a written transcript instead.")
    if "image-only" in text or ("ocr" in text and ("disabled" in text or " off" in text)):
        return ("It is a scan with no text to read, and reading scans (OCR) is off on this server.",
                "Turn on OCR in Settings, Features (or choose a vision model there), then retry.")
    if name in ("StorageLimitExceeded",) or "storage limit" in text or "collection is full" in text:
        return ("The collection has reached its storage limit.",
                "Remove sources you no longer need, or ask an admin to raise the limit.")
    if name in ("UploadTooLarge",) or "too large" in text or "larger than" in text:
        return ("The file is larger than this server accepts.",
                "Split it into smaller files, or ask an admin to raise the upload limit.")
    if name in ("BlockedContentError", "ContentRejectedError") or "refused by" in text or "blocked" in text:
        return ("This server's content rules refused it.",
                "Ask an admin what the rules allow, or remove the part they flag.")
    if "password" in text or "encrypted" in text:
        return ("The file is protected with a password.",
                "Save a copy without the password, then add that copy.")
    if "unsupported" in text or "not supported" in text or "no reader" in text or "unknown file type" in text             or "clio can't read" in text:
        return ("Clio cannot read this kind of file.",
                "Save it as PDF, Word or plain text, or register its type under Settings, Custom file types.")
    if name in ("ExtractionLimitExceeded", "ArchiveLimitError") or "limit" in text and "pars" in text:
        return ("Reading it took more time or memory than this server allows for one file.",
                "Split it into smaller files, then add those.")
    if name in ("PraFormatError",) or "corrupt" in text or "damaged" in text or "not a valid" in text \
            or "could not be read" in text or "failed to extract" in text or "no text" in text:
        return ("The file could not be read: it may be damaged, or not the format its name says.",
                "Open it to check it, save it again, then retry.")
    if "could not create any chunks" in text or "could not extract any pages" in text             or "no content" in text or "is empty" in text:
        return ("No text was found in it, so there is nothing to search.",
                "Check that the file is not empty. A scanned page or a picture needs OCR, "
                "which is turned on in Settings, Features.")
    if "local_source_roots" in text or "only an admin may add files" in text:
        return ("This server does not take files from that folder.",
                "Add the file from your browser instead, or ask an admin to allow the folder.")
    if name in ("FileNotFoundError", "NotADirectoryError", "IsADirectoryError")             or "file not found" in text or "not a file" in text or "no such file" in text:
        return ("The file is no longer where it was.",
                "Check that it still exists, then add it again.")
    if name == "LinkError" or (" from http" in text and "http " in text):
        return ("The page could not be fetched: the site answered with an error or did not answer.",
                "Check that the address opens in a browser, then retry.")
    if "embedding" in text and ("unavailable" in text or "not available" in text):
        return (MODEL_REASON,
                "Retry once the search model is ready (the footer says when).")
    return (GENERIC_REASON,
            "Retry. If it fails again, an admin can find the reason in the server log.")


MODEL_REASON = "The search model was not available."
