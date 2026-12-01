"""What every stage is handed. A stage reads its inputs from the ledger and
writes its outcome there, so nothing is passed from stage to stage in memory."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from clio_research.client import ClioClient
from clio_research.config import Config
from clio_research.ledger import Ledger


class StageError(Exception):
    """A stage cannot go on, and the run must not be called a success."""

    def __init__(self, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.detail = detail or {}


@dataclass
class Context:
    config: Config
    client: ClioClient
    ledger: Ledger
    run_id: str
    sleep: Callable[[float], None]
    now: Callable[[], float]
