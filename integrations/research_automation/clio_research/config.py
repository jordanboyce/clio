"""The config file, checked whole, and the one place the app key is read.

The file names where Clio is, which collection, which folder and where state
goes. It never holds a credential: an unknown key is an error, so a key pasted
into it is refused instead of being quietly kept on disk.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

KEY_ENV = "CLIO_RESEARCH_APP_KEY"
ENV_FILE_NAME = ".env"
DEFAULT_EXTENSIONS = (".pdf", ".md", ".txt")
API_PREFIX = "/api/v1"

_SECTIONS: dict[str, set[str]] = {
    "clio": {"base_url", "collection_id", "ca_file", "allow_insecure_http_hosts"},
    "source": {"root"},
    "state": {"dir"},
    "limits": {
        "max_file_mb", "connect_timeout_seconds", "read_timeout_seconds",
        "poll_interval_seconds", "poll_max_interval_seconds", "job_deadline_seconds",
        "reconcile_window_seconds", "read_attempts", "retry_backoff_seconds", "retry_deadline_seconds",
    },
}
# name -> (default, lowest allowed, highest allowed)
_LIMITS: dict[str, tuple[float, float, float]] = {
    "max_file_mb": (50, 1, 512),
    "connect_timeout_seconds": (10, 0.1, 60),
    "read_timeout_seconds": (60, 0.1, 600),
    "poll_interval_seconds": (2, 0.001, 60),
    "poll_max_interval_seconds": (15, 0.001, 300),
    "job_deadline_seconds": (1800, 0.001, 86400),
    # How long to keep looking for the document of an upload whose answer was lost.
    "reconcile_window_seconds": (300, 0, 86400),
    # A request that failed in passing: tries in all, the first wait, and the longest it may take.
    "read_attempts": (4, 1, 10),
    "retry_backoff_seconds": (0.5, 0, 60),
    "retry_deadline_seconds": (120, 0.001, 3600),
}
_COLLECTION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_ITEM_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

# Limits Clio's own API sets (api/v1.py): a question or query, and how many passages.
MAX_QUESTION_CHARS = 10_000
MAX_TOP_K = 20
MAX_QUESTIONS = 20
MAX_CHECKS = 50
DEPTHS = ("quick", "deep")
SEARCH_MODES = ("auto", "semantic", "keyword", "hybrid")
_BRIEFING_KEYS = {"enabled", "title", "depth", "top_k", "max_attempts_per_question", "max_ask_calls_per_run",
                  "ask_timeout_seconds", "questions"}
_QUESTION_KEYS = {"id", "text"}
_CHECK_KEYS = {"id", "query", "mode", "top_k", "expect_source"}


@dataclass(frozen=True)
class Question:
    id: str
    text: str


@dataclass(frozen=True)
class Check:
    """An operator's own retrieval check: a search, and optionally the source it must find."""

    id: str
    query: str
    mode: str
    top_k: int
    expect_source: Optional[str]


@dataclass(frozen=True)
class Briefing:
    enabled: bool = False
    title: str = "Briefing"
    depth: str = "quick"
    top_k: int = 8
    max_attempts_per_question: int = 2
    max_ask_calls_per_run: int = 20
    ask_timeout: float = 300.0
    questions: tuple[Question, ...] = ()


class ConfigError(ValueError):
    """Everything wrong with the configuration, at once."""

    def __init__(self, problems: list[str] | str):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Config:
    path: Path
    base_url: str
    collection_id: str
    ca_file: Optional[Path]
    allow_insecure_http_hosts: tuple[str, ...]
    source_root: Path
    extensions: tuple[str, ...]
    state_dir: Path
    max_file_bytes: int
    connect_timeout: float
    read_timeout: float
    poll_interval: float
    poll_max_interval: float
    job_deadline: float
    reconcile_window: float
    read_attempts: int
    retry_backoff: float
    retry_deadline: float
    briefing: Briefing = Briefing()
    checks: tuple[Check, ...] = ()

    @property
    def ledger_path(self) -> Path:
        return self.state_dir / "ledger.sqlite3"

    @property
    def artifacts_dir(self) -> Path:
        return self.state_dir / "artifacts"

    @property
    def clio_host(self) -> str:
        return urlsplit(self.base_url).hostname or ""


def _check_base_url(raw: Any, insecure_hosts: tuple[str, ...], problems: list[str]) -> str:
    if not isinstance(raw, str) or not raw.strip():
        problems.append("clio.base_url: the address of the Clio deployment is required")
        return ""
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https"):
        problems.append("clio.base_url: must start with https:// (or http:// for a listed local host)")
        return ""
    if parts.username or parts.password:
        # Never echo the address here: it holds a credential.
        problems.append("clio.base_url: must not contain a credential; the key is read from the environment")
        return ""
    if parts.query or parts.fragment:
        problems.append("clio.base_url: must not carry a query or fragment")
        return ""
    if not parts.hostname:
        problems.append("clio.base_url: has no host")
        return ""
    try:
        parts.port
    except ValueError:
        problems.append("clio.base_url: the port is not a number")
        return ""
    if parts.scheme == "http" and parts.hostname not in insecure_hosts:
        problems.append(
            f"clio.base_url: plain http to '{parts.hostname}' is refused. Use https, or list the host in "
            "clio.allow_insecure_http_hosts for a local test deployment"
        )
        return ""
    path = parts.path.rstrip("/")
    if path.endswith(API_PREFIX):
        path = path[: -len(API_PREFIX)]
    return f"{parts.scheme}://{parts.netloc}{path}"


def _resolve(base: Path, raw: Any, name: str, problems: list[str]) -> Optional[Path]:
    if not isinstance(raw, str) or not raw.strip():
        problems.append(f"{name}: a path is required")
        return None
    path = Path(raw.strip()).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def _int_in(table: dict, key: str, default: int, low: int, high: int, name: str, problems: list[str]) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        problems.append(f"{name}: must be a whole number from {low} to {high}")
        return default
    return value


def _unique_id(raw: Any, fallback: str, seen: set[str], name: str, problems: list[str]) -> str:
    item_id = fallback if raw is None else raw
    if not isinstance(item_id, str) or not _ITEM_ID.fullmatch(item_id):
        problems.append(f"{name}.id: lower-case letters, digits, '-' and '_' only")
        item_id = fallback
    if item_id in seen:
        problems.append(f"{name}.id: '{item_id}' is used more than once")
    seen.add(item_id)
    return item_id


def _text(raw: Any, name: str, problems: list[str]) -> str:
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_QUESTION_CHARS:
        problems.append(f"{name}: text of 1 to {MAX_QUESTION_CHARS} characters is required")
        return ""
    return raw.strip()


def _load_briefing(raw: Any, problems: list[str]) -> Briefing:
    if raw is None:
        return Briefing()
    if not isinstance(raw, dict):
        problems.append("[briefing]: must be a table")
        return Briefing()
    for key in raw:
        if key not in _BRIEFING_KEYS:
            problems.append(f"briefing.{key}: unknown setting")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        problems.append("briefing.enabled: must be true or false")
        enabled = False
    title = raw.get("title", "Briefing")
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        problems.append("briefing.title: 1 to 200 characters")
        title = "Briefing"
    depth = raw.get("depth", "quick")
    if depth not in DEPTHS:
        problems.append(f"briefing.depth: must be one of {', '.join(DEPTHS)}")
        depth = "quick"
    timeout = raw.get("ask_timeout_seconds", 300)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 1800:
        problems.append("briefing.ask_timeout_seconds: must be a number from 1 to 1800")
        timeout = 300
    listed = raw.get("questions", [])
    if not isinstance(listed, list) or len(listed) > MAX_QUESTIONS:
        problems.append(f"briefing.questions: a list of at most {MAX_QUESTIONS} questions")
        listed = []
    questions, seen = [], set()
    for index, item in enumerate(listed):
        name = f"briefing.questions[{index}]"
        if not isinstance(item, dict) or set(item) - _QUESTION_KEYS:
            problems.append(f"{name}: takes 'id' and 'text' only")
            continue
        questions.append(Question(_unique_id(item.get("id"), f"q{index + 1}", seen, name, problems),
                                  _text(item.get("text"), f"{name}.text", problems)))
    if enabled and not questions:
        problems.append("briefing.questions: at least one question is needed when briefing.enabled is true")
    return Briefing(
        enabled=enabled, title=title.strip(), depth=depth,
        top_k=_int_in(raw, "top_k", 8, 1, MAX_TOP_K, "briefing.top_k", problems),
        max_attempts_per_question=_int_in(raw, "max_attempts_per_question", 2, 1, 5,
                                          "briefing.max_attempts_per_question", problems),
        max_ask_calls_per_run=_int_in(raw, "max_ask_calls_per_run", 20, 1, 200,
                                      "briefing.max_ask_calls_per_run", problems),
        ask_timeout=float(timeout), questions=tuple(questions),
    )


def _load_checks(raw: Any, problems: list[str]) -> tuple[Check, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_CHECKS:
        problems.append(f"retrieval_checks: a list of at most {MAX_CHECKS} checks")
        return ()
    checks, seen = [], set()
    for index, item in enumerate(raw):
        name = f"retrieval_checks[{index}]"
        if not isinstance(item, dict) or set(item) - _CHECK_KEYS:
            problems.append(f"{name}: takes {', '.join(sorted(_CHECK_KEYS))} only")
            continue
        mode = item.get("mode", "auto")
        if mode not in SEARCH_MODES:
            problems.append(f"{name}.mode: must be one of {', '.join(SEARCH_MODES)}")
            mode = "auto"
        expect = item.get("expect_source")
        if expect is not None and not (isinstance(expect, str) and expect.startswith("local:") and len(expect) > 6):
            problems.append(f"{name}.expect_source: a source id as a summary shows it, such as local:reports/q3.txt")
            expect = None
        checks.append(Check(
            id=_unique_id(item.get("id"), f"check{index + 1}", seen, name, problems),
            query=_text(item.get("query"), f"{name}.query", problems), mode=mode,
            top_k=_int_in(item, "top_k", 5, 1, MAX_TOP_K, f"{name}.top_k", problems), expect_source=expect,
        ))
    return tuple(checks)


def load_config(path: Path | str) -> Config:
    """Read and check a config file. Raises ConfigError naming every problem."""
    path = Path(path).resolve()
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"config file is not valid TOML: {error}") from None

    problems: list[str] = []
    briefing = _load_briefing(data.pop("briefing", None), problems)
    checks = _load_checks(data.pop("retrieval_checks", None), problems)
    for section, body in data.items():
        if section not in _SECTIONS:
            problems.append(f"[{section}]: unknown section")
            continue
        if not isinstance(body, dict):
            problems.append(f"[{section}]: must be a table")
            continue
        for key in body:
            if key not in _SECTIONS[section]:
                problems.append(f"{section}.{key}: unknown setting (a credential never belongs in this file)")
    clio = data.get("clio") if isinstance(data.get("clio"), dict) else {}
    source = data.get("source") if isinstance(data.get("source"), dict) else {}
    state = data.get("state") if isinstance(data.get("state"), dict) else {}
    limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}

    hosts_raw = clio.get("allow_insecure_http_hosts", [])
    if not isinstance(hosts_raw, list) or not all(isinstance(h, str) and h.strip() for h in hosts_raw):
        problems.append("clio.allow_insecure_http_hosts: must be a list of host names")
        hosts_raw = []
    insecure_hosts = tuple(h.strip().lower() for h in hosts_raw)
    base_url = _check_base_url(clio.get("base_url"), insecure_hosts, problems)

    collection_id = clio.get("collection_id")
    if not isinstance(collection_id, str) or not _COLLECTION_ID.fullmatch(collection_id):
        problems.append("clio.collection_id: the id of the dedicated test collection is required")
        collection_id = ""

    ca_file: Optional[Path] = None
    if clio.get("ca_file"):
        ca_file = _resolve(path.parent, clio.get("ca_file"), "clio.ca_file", problems)
        if ca_file is not None and not ca_file.is_file():
            problems.append("clio.ca_file: no such file")

    source_root = _resolve(path.parent, source.get("root"), "source.root", problems)
    if source_root is not None and not source_root.is_dir():
        problems.append("source.root: no such folder")
    state_dir = _resolve(path.parent, state.get("dir"), "state.dir", problems)
    if source_root is not None and state_dir is not None and (
        state_dir == source_root or source_root in state_dir.parents
    ):
        problems.append("state.dir: must be outside source.root, or snapshots would be read as sources")

    numbers: dict[str, float] = {}
    for name, (default, low, high) in _LIMITS.items():
        value = limits.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            problems.append(f"limits.{name}: must be a number from {low:g} to {high:g}")
            value = default
        numbers[name] = float(value)

    if problems:
        raise ConfigError(problems)
    assert source_root is not None and state_dir is not None
    return Config(
        path=path,
        base_url=base_url,
        collection_id=collection_id,
        ca_file=ca_file,
        allow_insecure_http_hosts=insecure_hosts,
        source_root=source_root,
        extensions=DEFAULT_EXTENSIONS,
        state_dir=state_dir,
        max_file_bytes=int(numbers["max_file_mb"] * 1024 * 1024),
        connect_timeout=numbers["connect_timeout_seconds"],
        read_timeout=numbers["read_timeout_seconds"],
        poll_interval=numbers["poll_interval_seconds"],
        poll_max_interval=max(numbers["poll_max_interval_seconds"], numbers["poll_interval_seconds"]),
        job_deadline=numbers["job_deadline_seconds"],
        reconcile_window=numbers["reconcile_window_seconds"],
        read_attempts=int(numbers["read_attempts"]),
        retry_backoff=numbers["retry_backoff_seconds"],
        retry_deadline=numbers["retry_deadline_seconds"],
        briefing=briefing,
        checks=checks,
    )


def _from_env_file(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    try:
        data = path.read_bytes()
    except OSError as error:
        # Said apart from "no key": the cure is different (who may read the file, not where the key is).
        raise ConfigError(f"the {ENV_FILE_NAME} beside the config file is there and cannot be read "
                          f"({type(error).__name__}): check who may read it") from None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ConfigError(f"the {ENV_FILE_NAME} beside the config file is not UTF-8 text. Windows PowerShell's "
                          "'>' writes UTF-16: write the file with Set-Content -Encoding utf8, or an editor") from None
    for line in text.splitlines():
        name, separator, value = line.strip().partition("=")
        name = name.strip()
        if name.startswith("export "):
            name = name[len("export "):].strip()
        if separator and name == KEY_ENV:
            return value.strip().strip("'\"")
    return None


def read_app_key(config: Config, env: Optional[Mapping[str, str]] = None) -> str:
    """The registered app's credential: from the environment, else from an
    untracked .env beside the config file. Never from an argument, never logged."""
    env = os.environ if env is None else env
    key = (env.get(KEY_ENV) or "").strip() or (_from_env_file(config.path.parent / ENV_FILE_NAME) or "")
    if not key:
        raise ConfigError(
            f"no app key: set {KEY_ENV} in the environment, or in an untracked {ENV_FILE_NAME} beside the config file"
        )
    if any(ch.isspace() or not 32 < ord(ch) < 127 for ch in key):
        raise ConfigError(f"{KEY_ENV}: the key contains whitespace or characters a key cannot have")
    return key
