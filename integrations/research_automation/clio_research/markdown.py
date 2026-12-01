"""Text from outside, made inert before it is written into a Markdown file.

A draft is read by a person deciding whether to trust it. A model's answer, a
file name or a value from a response must not be able to draw a heading, a
link, an image or a "checked" line of its own there.
"""

from __future__ import annotations

import re
from typing import Any

_SPECIAL = re.compile(r"([\\`*_\[\]<>#|~!&])")
_BREAKS = re.compile(r"[\x00-\x1f\x7f\u0085  ]+")


def text(value: Any) -> str:
    """One line of running text in which nothing is markup."""
    return _SPECIAL.sub(r"\\\1", _BREAKS.sub(" ", str(value)))


def code(value: Any) -> str:
    """A code span that cannot be closed from inside, on one line, safe in a table cell."""
    flat = _BREAKS.sub(" ", str(value)).strip() or " "
    longest = max((len(run) for run in re.findall(r"`+", flat)), default=0)
    fence, pad = "`" * (longest + 1), " " if longest else ""
    return f"{fence}{pad}{flat.replace('|', chr(92) + '|')}{pad}{fence}"
