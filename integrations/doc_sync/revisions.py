"""Controlled-document revision parser and supersede-chain detector.

Recognizes standard engineering, manufacturing (AS9100/ISO 9001), and policy
revision naming patterns:
  - QP-8.7 rev C.pdf        -> stem "qp-8.7", rev ("alpha", "C")
  - WI-2140_RevG.pdf        -> stem "wi-2140", rev ("alpha", "G")
  - SOP-102-R3.docx         -> stem "sop-102", rev ("num", (3,))
  - Policy_v1.2.md          -> stem "policy", rev ("num", (1, 2))
  - ECN-0419_Rev_12.pdf     -> stem "ecn-0419", rev ("num", (12,))
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

_REV_PATTERN = re.compile(
    r"(?P<sep>[\s._-]+)(?:"
    r"(?:rev(?:ision)?[\s._-]*)(?P<rev_alnum>[A-Za-z]{1,2}|\d+(?:\.\d+)*)"
    r"|(?P<r_num>[Rr]\d+(?:\.\d+)*)"
    r"|(?P<v_num>[Vv]\d+(?:\.\d+)*)"
    r")$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedRevision:
    filename: str
    family_key: str
    rev_label: str
    sort_key: Tuple[int, Tuple[int, ...], str]


def _rev_sort_key(label: str) -> Tuple[int, Tuple[int, ...], str]:
    clean = label.strip().upper()
    if re.fullmatch(r"\d+(?:\.\d+)*", clean):
        nums = tuple(int(p) for p in clean.split("."))
        return (1, nums, clean)
    # Letter revisions: A < B < ... < Z < AA < AB
    if re.fullmatch(r"[A-Z]{1,3}", clean):
        return (0, (len(clean),), clean)
    return (2, (), clean)


def parse_revision(filename: str) -> Optional[ParsedRevision]:
    """Parse a controlled-document revision suffix from a filename."""
    base = os.path.basename(filename)
    stem, _ext = os.path.splitext(base)
    m = _REV_PATTERN.search(stem)
    if not m:
        return None
    raw = m.group("rev_alnum") or m.group("r_num") or m.group("v_num") or ""
    if raw[:1] in ("r", "R", "v", "V") and len(raw) > 1 and raw[1].isdigit():
        raw = raw[1:]
    family = re.sub(r"[\s_-]+", "-", stem[: m.start()].strip().lower()).strip("-.")
    if not family or not raw:
        return None
    return ParsedRevision(
        filename=base,
        family_key=family,
        rev_label=raw.upper(),
        sort_key=_rev_sort_key(raw),
    )


def detect_supersede_pairs(filenames: Iterable[str]) -> List[Dict[str, str]]:
    """Return ordered [{older, newer, family, older_rev, newer_rev}] pairs.

    For any document family with 2+ revisions, each older revision is paired
    with the highest revision in that family so operators (or Clio's supersede
    workflow) can mark older revisions as replaced.
    """
    families: Dict[str, List[ParsedRevision]] = {}
    seen: set = set()
    for name in filenames:
        base = os.path.basename(name)
        if base in seen:
            continue
        seen.add(base)
        parsed = parse_revision(base)
        if parsed:
            families.setdefault(parsed.family_key, []).append(parsed)

    pairs: List[Dict[str, str]] = []
    for family, items in sorted(families.items()):
        if len(items) < 2:
            continue
        ordered = sorted(items, key=lambda item: (item.sort_key, item.filename))
        latest = ordered[-1]
        for older in ordered[:-1]:
            if older.rev_label == latest.rev_label:
                continue
            pairs.append({
                "family": family,
                "older": older.filename,
                "older_rev": older.rev_label,
                "newer": latest.filename,
                "newer_rev": latest.rev_label,
            })
    return pairs
