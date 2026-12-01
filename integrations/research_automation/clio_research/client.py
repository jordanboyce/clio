"""The only code that talks to Clio, and only to /api/v1.

Three failures are kept apart, because what may be done next differs:

* ``ApiError``: Clio answered, and said no. Its ``code`` is what to branch on.
* ``NotSent``: no connection was made, so nothing reached Clio.
* ``ResponseLost``: the request went out and no usable answer came back. For an
  upload that means a job may or may not exist, and the caller must not repeat it.

Safety that lives here: certificates are always verified, a redirect is never
followed (so the credential cannot be sent to another origin), connecting and
reading have separate bounded timeouts, and an error carries the status, a
short code, the request id and, for a 4xx, at most 300 characters of what Clio
said was wrong, never the rest of a response body. Those few pieces are chosen
by whatever answered, so each is cut to length, put on one line and has the
app key taken out of it before anything else sees it.
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode, urlsplit

from clio_research import __version__
from clio_research.config import API_PREFIX

USER_AGENT = f"clio-research/{__version__}"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
LIST_PAGE_SIZE = 100
MAX_LIST_PAGE_SIZE = 500   # the most one page may hold (api/v1.py, MAX_LIST_LIMIT)
MAX_SCOPE_IDS = 1000       # the most document ids one search or ask may name (api/v1.py)
_DETAIL_CHARS = 300
_CODE_CHARS = 64
_REQUEST_ID_CHARS = 80
_NOT_A_TOKEN = re.compile(r"[^A-Za-z0-9_.:\-\[\]]")
REDACTED = "[redacted]"
_SEND_CHUNK = 1 << 16
_CONTENT_TYPES = {".pdf": "application/pdf", ".md": "text/markdown", ".txt": "text/plain"}


class ClientError(Exception):
    """Any failure to get an answer from Clio."""


class ApiError(ClientError):
    def __init__(self, method: str, route: str, status: int, code: str, detail: str = "",
                 request_id: Optional[str] = None, retry_after: Optional[int] = None):
        self.method, self.route, self.status, self.code = method, route, status, code
        self.detail, self.request_id, self.retry_after = detail, request_id, retry_after
        said = f"{method} {route} answered {status} {code}"
        super().__init__(f"{said} (request {request_id})" if request_id else said)

    def as_detail(self) -> dict[str, Any]:
        """What a summary may keep about this answer."""
        kept: dict[str, Any] = {"status": self.status, "code": self.code}
        if self.request_id:
            kept["request_id"] = self.request_id
        if self.detail and 400 <= self.status < 500:
            kept["server_said"] = self.detail
        return kept


class ScopeTooLarge(ValueError):
    """More documents are in scope than one request may name."""


class NotSent(ClientError):
    """No connection was made: nothing reached Clio."""


class ResponseLost(ClientError):
    """The request was sent and no usable answer came back."""


@dataclass
class RetryPolicy:
    """How often, and for how long, a request that failed in passing is repeated."""

    attempts: int = 4                 # tries in all, the first included
    backoff: float = 0.5              # the first wait; doubled each time
    deadline: float = 120.0           # no wait is started that would pass this many seconds
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic


# A gateway or Clio itself saying "not just now". Nothing about the request was wrong.
_PASSING_STATUSES = (502, 503, 504)
RATE_LIMITED = "rate_limited"


def in_passing(error: BaseException) -> bool:
    """Did this failure say nothing against the request itself, so that the same
    request might well succeed later? The client has already tried a few times
    by the time one of these is raised; this is for whoever decides about a
    much later try."""
    if isinstance(error, (NotSent, ResponseLost)):
        return True
    if isinstance(error, ApiError):
        return error.status in _PASSING_STATUSES or (error.status == 429 and error.code == RATE_LIMITED)
    return False


def _one_line(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return " ".join(text.split())[:_DETAIL_CHARS]


class ClioClient:
    def __init__(self, base_url: str, key: str, *, ca_file: Optional[Path] = None,
                 connect_timeout: float = 10.0, read_timeout: float = 60.0,
                 retry: Optional[RetryPolicy] = None):
        self._retry = retry or RetryPolicy()
        parts = urlsplit(base_url)
        self._https = parts.scheme == "https"
        self._host = parts.hostname or ""
        self._port = parts.port
        self._base_path = parts.path.rstrip("/") + API_PREFIX
        self._key = key
        self._ca_file = ca_file
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self.list_page_size = MAX_LIST_PAGE_SIZE   # for a walk of the whole collection

    def ssl_context(self) -> ssl.SSLContext:
        """Certificate and host name checked against the system store or the given CA file."""
        return ssl.create_default_context(cafile=str(self._ca_file) if self._ca_file else None)

    # ── transport ────────────────────────────────────────────────────────────

    @staticmethod
    def scoped(document_ids: Sequence[str]) -> list[str]:
        """The ids a scoped request is limited to: never none, never more than the API takes.

        Clio reads an empty list as "no selection", which is the whole
        collection, so nothing in scope is refused here and never sent. Too
        many is refused too: trimming the list would quietly leave documents
        out, and sending it would be a 422.
        """
        ids = list(dict.fromkeys(str(d).strip() for d in document_ids if str(d).strip()))
        if not ids:
            raise ValueError("a scoped request needs at least one document id: an empty list "
                             "would cover the whole collection")
        if len(ids) > MAX_SCOPE_IDS:
            raise ScopeTooLarge(f"{len(ids)} documents are in scope and one request takes at most {MAX_SCOPE_IDS}")
        return ids

    def _connect(self, read_timeout: Optional[float] = None) -> http.client.HTTPConnection:
        try:
            if self._https:
                connection: http.client.HTTPConnection = http.client.HTTPSConnection(
                    self._host, self._port, timeout=self._connect_timeout, context=self.ssl_context())
            else:
                connection = http.client.HTTPConnection(self._host, self._port, timeout=self._connect_timeout)
            connection.connect()
        except (OSError, http.client.HTTPException) as error:
            raise NotSent(f"could not connect to {self._host} ({type(error).__name__})") from None
        connection.sock.settimeout(read_timeout or self._read_timeout)
        return connection

    def _request(self, method: str, route: str, *, query: Optional[Mapping[str, Any]] = None,
                 headers: Optional[Mapping[str, str]] = None, body: Iterable[bytes] = (),
                 length: Optional[int] = None, read_timeout: Optional[float] = None) -> Any:
        connection = self._connect(read_timeout)
        target = self._base_path + route + (f"?{urlencode(query)}" if query else "")
        try:
            connection.putrequest(method, target, skip_accept_encoding=True)
            connection.putheader("Authorization", f"Bearer {self._key}")
            connection.putheader("Accept", "application/json")
            connection.putheader("User-Agent", USER_AGENT)
            if length is not None:
                connection.putheader("Content-Length", str(length))
            for name, value in (headers or {}).items():
                connection.putheader(name, value)
            connection.endheaders()
            for chunk in body:
                connection.send(chunk)
            response = connection.getresponse()
            data = response.read(MAX_RESPONSE_BYTES + 1)
            status = response.status
            request_id = self._token(response.getheader("X-Request-ID"), _REQUEST_ID_CHARS) or None
            retry_after = response.getheader("Retry-After")
        except (OSError, http.client.HTTPException) as error:
            raise ResponseLost(f"{method} {route}: no answer ({type(error).__name__})") from None
        finally:
            connection.close()

        def refused(code: str, detail: str = "") -> ApiError:
            wait = int(retry_after) if retry_after and retry_after.isdigit() else None
            return ApiError(method, route, status, code, detail, request_id, wait)

        if 300 <= status < 400:
            raise refused("redirect_refused", "Clio answered with a redirect, which is never followed")
        if not 200 <= status < 300:
            code, detail = "error", ""
            try:
                payload = json.loads(data)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                code = self._token(payload.get("code"), _CODE_CHARS) or code
                detail = _one_line(self._without_the_key(_one_line(payload.get("detail", ""))))
            raise refused(code, detail)
        if len(data) > MAX_RESPONSE_BYTES:
            raise refused("response_too_large")
        try:
            payload = json.loads(data)
        except ValueError:
            raise refused("bad_response") from None
        if not isinstance(payload, dict):
            raise refused("bad_response")
        return payload

    def _without_the_key(self, text: str) -> str:
        return text.replace(self._key, REDACTED) if self._key else text

    def _token(self, value: Any, limit: int) -> str:
        """A value the other end chose, as one short word with nothing of the key in it."""
        if value is None:
            return ""
        return _NOT_A_TOKEN.sub("_", self._without_the_key(str(value)))[:limit]

    def _repeating(self, send: Callable[[], Any], *, is_read: bool) -> Any:
        """Send, and send again when that is safe.

        A read may be repeated after any failure that says nothing against the
        request itself: no connection, no answer, a 502/503/504, or a rate limit.
        Anything that changes Clio (``is_read=False``) is repeated only when the
        failure shows nothing was done: no connection was made, or the rate
        limiter turned the request away before it reached a route. A lost answer
        or a server error is never such a case.

        A refusal that would only be repeated (401, 403, 404, 422, a spent daily
        budget) is raised at once.
        """
        policy = self._retry
        started = policy.now()
        wait = policy.backoff
        for attempt in range(1, policy.attempts + 1):
            try:
                return send()
            except ApiError as error:
                turned_away = error.status == 429 and error.code == RATE_LIMITED
                if not (turned_away or (is_read and error.status in _PASSING_STATUSES)):
                    raise
                failure: ClientError = error
                pause = error.retry_after if error.retry_after is not None else wait
            except NotSent as error:
                failure, pause = error, wait
            except ResponseLost as error:
                if not is_read:
                    raise
                failure, pause = error, wait
            if attempt == policy.attempts or policy.now() - started + pause > policy.deadline:
                raise failure
            policy.sleep(pause)
            wait *= 2
        raise AssertionError("unreachable")

    def _read(self, method: str, route: str, **options: Any) -> Any:
        return self._repeating(lambda: self._request(method, route, **options), is_read=True)

    def _post_json(self, route: str, payload: Mapping[str, Any]) -> Any:
        """A POST that only reads (a search). Never used for anything that changes Clio."""
        data = json.dumps(payload).encode("utf-8")
        return self._read("POST", route, headers={"Content-Type": "application/json"},
                          body=(data,), length=len(data))

    @staticmethod
    def _collection(collection_id: str) -> str:
        return f"/collections/{quote(collection_id, safe='')}"

    # ── the routes ───────────────────────────────────────────────────────────

    def me(self) -> dict[str, Any]:
        return self._read("GET", "/me")

    def collections(self) -> list[dict[str, Any]]:
        return list(self._read("GET", "/collections").get("collections") or [])

    def upload(self, collection_id: str, upload_name: str, path: Path, size: int) -> dict[str, Any]:
        """Send one file. One file to a request, so a lost answer concerns one source."""
        boundary = f"clio-research-{uuid.uuid4().hex}"
        content_type = _CONTENT_TYPES.get(Path(upload_name).suffix, "application/octet-stream")
        head = (f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="files"; filename="{upload_name}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n").encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")

        def parts() -> Iterator[bytes]:
            yield head
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(_SEND_CHUNK), b""):
                    yield chunk
            yield tail

        return self._repeating(lambda: self._request(
            "POST", f"{self._collection(collection_id)}/documents",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            body=parts(), length=len(head) + size + len(tail),
        ), is_read=False)

    def job(self, job_id: int) -> dict[str, Any]:
        return self._read("GET", f"/jobs/{int(job_id)}")

    def list_documents(self, collection_id: str, *, name_contains: Optional[str] = None,
                       limit: int = LIST_PAGE_SIZE, offset: int = 0) -> dict[str, Any]:
        query: dict[str, Any] = {"limit": limit, "offset": offset, "sort": "name"}
        if name_contains:
            query["name_contains"] = name_contains
        return self._read("GET", f"{self._collection(collection_id)}/documents", query=query)

    def document_text(self, collection_id: str, document_id: str, *, max_chars: int = 2000) -> dict[str, Any]:
        return self._read(
            "GET", f"{self._collection(collection_id)}/documents/{quote(document_id, safe='')}/text",
            query={"max_chars": max_chars},
        )

    def search(self, collection_id: str, query: str, *, document_ids: Sequence[str],
               mode: str = "keyword", top_k: int = 5) -> dict[str, Any]:
        """Search inside the given documents, and nowhere else."""
        return self._post_json(f"{self._collection(collection_id)}/search", {
            "query": query, "mode": mode, "top_k": top_k, "filters": {"document_ids": self.scoped(document_ids)},
        })

    def ask(self, collection_id: str, question: str, *, document_ids: Sequence[str], depth: str = "quick",
            top_k: int = 8, use_cache: bool = True, read_timeout: Optional[float] = None) -> dict[str, Any]:
        """A cited answer from the deployment's own model, limited to the given documents.

        This is the one request here that can cost money, so it is repeated only
        when Clio's answer shows no model was run: no connection was made, or
        the rate limiter turned it away. A lost answer or a failed one is the
        caller's to count and bound.
        """
        data = json.dumps({
            "question": question, "depth": depth, "top_k": top_k,
            "document_ids": self.scoped(document_ids), "use_cache": use_cache,
        }).encode("utf-8")
        return self._repeating(lambda: self._request(
            "POST", f"{self._collection(collection_id)}/ask", headers={"Content-Type": "application/json"},
            body=(data,), length=len(data), read_timeout=read_timeout,
        ), is_read=False)
