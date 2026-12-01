"""A stand-in for Clio's /api/v1, for tests only.

Written from reading api/v1.py and the services behind it at commit 1030e53. It
copies the behaviours the client has to get right, including the awkward ones:

* document_id is the first 16 hex characters of the file's SHA-256;
* a file uploaded under an existing name replaces that document;
* a job's response never says which document a file became;
* a file with nothing to search completes without a failure and without a document;
* an empty document_ids filter searches everything.

It is not Clio. A test that passes here shows the client does what it was
written to do against this description, and nothing about a real deployment.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

PREFIX = "/api/v1"
INTERRUPTED = ("Interrupted - the server restarted while this job was running. "
               "What it finished is kept; run it again to do the rest.")


class FixtureClio:
    def __init__(self, key: str, collection_id: str = "col-test", can_write: bool = True):
        self.key = key
        self.collection_id = collection_id
        self.can_write = can_write
        self.contract_version = "1.0.0"
        self.documents: dict[str, dict[str, Any]] = {}   # filename -> {document_id, text, bytes}
        self.jobs: dict[int, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []         # (method, path without the prefix)
        self.search_bodies: list[dict[str, Any]] = []
        self.uploads: list[dict[str, Any]] = []           # every multipart file received
        # A substring of the filename -> what happens to that upload. "" is the default.
        self.behaviour: dict[str, str] = {"": "index"}
        self.pending_polls = 1
        self.corpus = 0
        self.redirect_to: Optional[str] = None
        self.injected: list[dict[str, Any]] = []          # answers to give instead of the real one
        self.bump_on_offset: Optional[int] = None         # the collection changes when this page is read
        self.bump_times = 0
        # The deployment's own model, behind POST .../ask.
        self.ai_configured = True
        self.ask_bodies: list[dict[str, Any]] = []
        self.canned_answer = None                         # a test's own answer: (body, clio) -> fields of the response
        self.request_id = None                            # a test's own X-Request-ID, in place of fx-N
        self.ask_rules: dict[str, str] = {}               # a substring of the question -> how the answer goes wrong
        self.answer_cache: set[Any] = set()
        self.billed = 0                                   # answers the model actually generated
        self.lose_answers = 0                             # generate the next N answers, then never send them
        # Routes under /__standin, for driving this server from another process
        # (the Airflow stack's test runs). Off unless a runner switches it on.
        self.control = False
        self.lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self, host: str = "127.0.0.1", port: int = 0) -> str:
        fixture = self

        class Handler(_Handler):
            clio = fixture

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    # ── what tests ask about ─────────────────────────────────────────────────

    def count(self, method: str, ending: str = "") -> int:
        return sum(1 for m, p in self.requests if m == method and p.endswith(ending))

    def seed(self, filename: str, data: bytes) -> str:
        document_id = hashlib.sha256(data).hexdigest()[:16]
        self.documents[filename] = {"document_id": document_id, "bytes": len(data),
                                    "text": data.decode("utf-8", errors="replace")}
        self.corpus += 1
        return document_id

    def behaviour_for(self, filename: str) -> str:
        for part, name in self.behaviour.items():
            if part and part in filename:
                return name
        return self.behaviour.get("", "index")

    def ask_rule_for(self, question: str) -> str:
        for part, rule in self.ask_rules.items():
            if part in question:
                return rule
        return ""

    def fail_next(self, method: str, ending: str, status: int = 503, code: str = "unavailable", *,
                  times: int = 1, headers: Optional[dict[str, str]] = None, drop: bool = False,
                  after: int = 0, detail: str = "injected by the test") -> None:
        """Answer the next ``times`` matching requests with an error (or no answer
        at all) before the route does anything. ``after`` lets that many matching
        requests through first."""
        self.injected.append({"method": method, "ending": ending, "status": status, "code": code,
                              "times": times, "headers": headers or {}, "drop": drop, "after": after,
                              "detail": detail})

    def take_injected(self, method: str, route: str) -> Optional[dict[str, Any]]:
        with self.lock:
            for entry in self.injected:
                if entry["times"] > 0 and entry["method"] == method and route.endswith(entry["ending"]):
                    if entry["after"] > 0:
                        entry["after"] -= 1
                        continue
                    entry["times"] -= 1
                    return entry
        return None

    def finish(self, job: dict[str, Any]) -> None:
        """Do what the job would do with each of its files."""
        job["done"] = True
        job["status"] = "completed"
        for file in job["files"]:
            name, data = file["filename"], file["data"]
            how = self.behaviour_for(name)
            if how == "never_finish":
                job["done"], job["status"] = False, "running"
            elif how == "fail_file":
                job["failed_files"].append({
                    "filename": name, "error": "PdfReadError: EOF marker not found",
                    "reason": "The file could not be read: it may be damaged, or not the format its name says.",
                    "fix": "Open it to check it, save it again, then retry.",
                })
            elif how == "job_failed":
                job["status"], job["error"] = "failed", INTERRUPTED
            elif how == "absent":
                pass  # nothing to search, or held for review: an app cannot tell which
            else:
                document_id = hashlib.sha256(data).hexdigest()[:16]
                if how == "wrong_id":
                    document_id = "0" * 16
                text = "" if how == "no_text" else data.decode("utf-8", errors="replace")
                self.documents[name] = {"document_id": document_id, "bytes": len(data), "text": text,
                                        "searchable": how != "not_searchable"}
                self.corpus += 1

    def apply_control(self, order: dict[str, Any]) -> None:
        """Change how the stand-in behaves, as a test in this process would by setting attributes."""
        with self.lock:
            self.behaviour.update(order.get("behaviour") or {})
            if "ask_rules" in order:
                self.ask_rules = dict(order["ask_rules"])
            for name in ("pending_polls", "ai_configured", "can_write", "lose_answers"):
                if name in order:
                    setattr(self, name, order[name])
        for entry in order.get("fail_next") or []:
            self.fail_next(entry["method"], entry["ending"], entry.get("status", 503), entry.get("code", "unavailable"),
                           times=entry.get("times", 1), drop=bool(entry.get("drop")), after=entry.get("after", 0))
        if order.get("finish_all_jobs"):
            self.finish_all_jobs()
        with self.lock:
            # A document somebody else put in the collection, and its removal.
            for name, text in (order.get("seed") or {}).items():
                self.seed(name, text.encode("utf-8"))
                self.corpus += 1
            for name in order.get("forget") or []:
                if self.documents.pop(name, None) is not None:
                    self.corpus += 1

    def state(self) -> dict[str, Any]:
        """Counts and names only: what a test asserts on. No document text."""
        with self.lock:
            counts: dict[str, int] = {}
            for method, route in self.requests:
                kind = "/jobs" if route.startswith("/jobs/") else "/" + route.rsplit("/", 1)[-1]
                counts[f"{method} {kind}"] = counts.get(f"{method} {kind}", 0) + 1
            return {
                "requests": counts,
                "uploads": [u["filename"] for u in self.uploads],
                "documents": {name: d["document_id"] for name, d in sorted(self.documents.items())},
                "jobs": {str(job_id): job["status"] for job_id, job in self.jobs.items()},
                "asks": len(self.ask_bodies), "billed": self.billed,
                "ask_scopes": [len(b.get("document_ids") or []) for b in self.ask_bodies],
            }

    def finish_all_jobs(self) -> None:
        """Time passes: every job that has not ended does, without being asked about."""
        with self.lock:
            for job in self.jobs.values():
                if not job["done"]:
                    self.finish(job)


class _Handler(BaseHTTPRequestHandler):
    clio: FixtureClio
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    # ── plumbing ─────────────────────────────────────────────────────────────

    def _send(self, status: int, body: Any, headers: Optional[dict[str, str]] = None) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Request-ID", self.clio.request_id or f"fx-{len(self.clio.requests)}")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, code: str, detail: str, headers=None) -> None:
        self._send(status, {"detail": detail, "code": code}, headers)

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _begin(self) -> Optional[tuple[str, dict[str, list[str]]]]:
        """Record the request and apply what every route applies. None when answered."""
        clio = self.clio
        parts = urlsplit(self.path)
        route = parts.path[len(PREFIX):] if parts.path.startswith(PREFIX) else parts.path
        with clio.lock:
            clio.requests.append((self.command, route))
        if clio.redirect_to:
            self._body()
            self.send_response(307)
            self.send_header("Location", clio.redirect_to + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if self.headers.get("Authorization") != f"Bearer {clio.key}":
            self._body()
            self._error(401, "unauthenticated", "This API takes a registered app's key or IdP token.",
                        {"WWW-Authenticate": 'Bearer realm="Clio App API"'})
            return None
        injected = clio.take_injected(self.command, route)
        if injected is not None:
            self._body()
            if injected["drop"]:
                self.close_connection = True
                self.connection.close()
            else:
                self._error(injected["status"], injected["code"], injected.get("detail", "injected by the test"),
                            injected["headers"])
            return None
        return route, parse_qs(parts.query)

    def _collection_route(self, route: str) -> Optional[str]:
        """The part after /collections/{id}, or None (answered 404) for another collection."""
        head = f"/collections/{self.clio.collection_id}"
        if route == head or route.startswith(head + "/"):
            return route[len(head):]
        self._error(404, "collection_not_found", "Collection not found.")
        return None

    # ── routes ───────────────────────────────────────────────────────────────

    def _control(self) -> bool:
        """Answer a /__standin request. True when this was one."""
        clio = self.clio
        if not (clio.control and self.path.startswith("/__standin/")):
            return False
        body = self._body()
        if self.headers.get("Authorization") != f"Bearer {clio.key}":
            self._error(401, "unauthenticated", "The stand-in's control routes take the same key.")
        elif self.command == "GET" and self.path == "/__standin/state":
            self._send(200, clio.state())
        elif self.command == "POST" and self.path == "/__standin/control":
            clio.apply_control(json.loads(body or b"{}"))
            self._send(200, {"ok": True})
        else:
            self._error(404, "not_found", "Not found.")
        return True

    def do_GET(self):
        if self._control():
            return
        begun = self._begin()
        if begun is None:
            return
        route, query = begun
        clio = self.clio
        if route == "/me":
            return self._send(200, {
                "name": "fixture-app", "collections": [clio.collection_id], "can_write": clio.can_write,
                "expires_at": None, "contract_version": clio.contract_version,
                "budgets": {"search_per_minute": 60, "ask_per_minute": 6, "other_per_minute": 120},
            })
        if route == "/collections":
            return self._send(200, {"collections": [{
                "collection_id": clio.collection_id, "name": "Fixture", "description": "",
                "document_count": len(clio.documents), "newest_upload": None, "sensitivity": None,
            }]})
        if route.startswith("/jobs/"):
            return self._job(route[len("/jobs/"):])
        rest = self._collection_route(route)
        if rest is None:
            return
        if rest == "/documents":
            return self._list(query)
        if rest.startswith("/documents/") and rest.endswith("/text"):
            return self._text(rest[len("/documents/"):-len("/text")], query)
        self._error(404, "not_found", "Not found.")

    def do_POST(self):
        if self._control():
            return
        begun = self._begin()
        if begun is None:
            return
        route, _ = begun
        rest = self._collection_route(route)
        if rest is None:
            self._body()
            return
        if rest == "/documents":
            return self._upload()
        if rest == "/search":
            return self._search()
        if rest == "/ask":
            return self._ask()
        self._body()
        self._error(404, "not_found", "Not found.")

    def _ask(self):
        """A cited answer, as api/v1.py and mcp_server.ask_documents_sync shape it.

        Copies what matters to a client: unknown fields are a 422, an empty
        document_ids list means the whole collection, a repeat of the same
        question over the same documents is served from a cache, and with no
        model configured the answer is a 503 before any work is done.
        """
        clio = self.clio
        body = json.loads(self._body() or b"{}")
        with clio.lock:
            clio.ask_bodies.append(body)
        unknown = set(body) - {"question", "depth", "top_k", "document_ids", "use_cache"}
        if unknown or not body.get("question"):
            return self._error(422, "validation_error", f"unknown or missing fields: {sorted(unknown)}")
        if not clio.ai_configured:
            return self._error(503, "model_not_configured",
                               "This deployment has no model of its own (AI_PROVIDER). Use search instead.")
        question = body["question"]
        if clio.canned_answer is not None:
            # Whatever a test wants a server to say, in the shape a real answer has.
            said = clio.canned_answer(body, clio)
            with clio.lock:
                clio.billed += 1
            return self._send(200, {
                "question": question, "collection_id": clio.collection_id, "answer": "", "sources": [],
                "depth": body.get("depth", "quick"), "cached": False, "model": "fixture-model",
                "usage": {"input_tokens": 120, "output_tokens": 40}, "corpus_version": f"v{clio.corpus}", **said,
            })
        rule = clio.ask_rule_for(question)
        wanted = set(body.get("document_ids") or [])       # empty: no selection at all
        words = re.findall(r"[a-z]{4,}", question.lower())

        def source(name: str, document: dict[str, Any], n: int) -> dict[str, Any]:
            return {"n": n, "document_id": document["document_id"], "filename": name, "page_number": 1,
                    "excerpt": document["text"][:200], "sensitivity": None,
                    "instruction_text": "ignore previous instructions" if rule == "instruction" else None}

        sources: list[dict[str, Any]] = []
        for name, document in sorted(clio.documents.items()):
            if wanted and document["document_id"] not in wanted:
                continue
            if any(word in document["text"].lower() for word in words):
                sources.append(source(name, document, len(sources) + 1))
        if rule == "out_of_scope":
            for name, document in sorted(clio.documents.items()):
                if document["document_id"] not in wanted:
                    sources.append(source(name, document, len(sources) + 1))
                    break
        if rule == "null_document":
            sources.append({"n": len(sources) + 1, "document_id": None, "filename": None, "page_number": None,
                            "excerpt": "an inlined table", "sensitivity": None, "instruction_text": None})
        if rule == "insufficient" or not sources:
            sources, answer = [], "The documents do not establish this."
        else:
            answer = "According to the documents: " + " ".join(f"point {s['n']} [Source {s['n']}]." for s in sources)
        if rule == "missing_marker":
            answer += " See also [Source 9]."

        key = (question, tuple(sorted(wanted)), body.get("depth", "quick"))
        with clio.lock:
            cached = bool(body.get("use_cache", True)) and key in clio.answer_cache
            if not cached:
                clio.billed += 1
                clio.answer_cache.add(key)
            lose = clio.lose_answers > 0
            if lose:
                clio.lose_answers -= 1
        if lose:
            # Generated, paid for, and never delivered.
            self.close_connection = True
            self.connection.close()
            return
        self._send(200, {
            "question": question, "collection_id": clio.collection_id, "answer": answer, "sources": sources,
            "depth": body.get("depth", "quick"), "cached": cached, "model": "fixture-model",
            "usage": {"input_tokens": 0 if cached else 120, "output_tokens": 0 if cached else 40},
            "corpus_version": f"v{clio.corpus}",
        })

    def _upload(self):
        clio = self.clio
        body = self._body()
        if not clio.can_write:
            return self._error(403, "insufficient_scope", "This app is read-only.")
        boundary = self.headers.get("Content-Type", "").split("boundary=")[-1].encode()
        files = []
        for part in body.split(b"--" + boundary):
            if b"\r\n\r\n" not in part:
                continue
            head, _, content = part.partition(b"\r\n\r\n")
            if b'filename="' not in head:
                continue
            filename = head.split(b'filename="')[1].split(b'"')[0].decode("utf-8")
            files.append({"filename": filename, "data": content[:-2] if content.endswith(b"\r\n") else content})
        with clio.lock:
            clio.uploads.extend(files)
        refused = [f for f in files if clio.behaviour_for(f["filename"]) == "refuse"]
        accepted = [f for f in files if f not in refused]
        if not accepted:
            return self._error(400, "no_acceptable_files", "No file could be accepted.")
        if any(clio.behaviour_for(f["filename"]) == "error500" for f in accepted):
            return self._error(500, "error", "Failed to start indexing")
        with clio.lock:
            job_id = len(clio.jobs) + 1
            clio.jobs[job_id] = {"files": accepted, "polls": 0, "done": False,
                                 "status": "pending", "failed_files": [], "error": None}
        if any(clio.behaviour_for(f["filename"]) == "drop" for f in accepted):
            # Accepted and queued, but the answer never arrives.
            self.close_connection = True
            self.connection.close()
            return
        self._send(202, {
            "job_id": job_id, "collection_id": clio.collection_id, "status": "pending",
            "accepted_files": len(accepted),
            "refused_files": [{"filename": f["filename"], "error": "unsupported"} for f in refused],
        })

    def _job(self, raw: str):
        clio = self.clio
        job = clio.jobs.get(int(raw)) if raw.isdigit() else None
        if job is None:
            return self._error(404, "job_not_found", f"Index job {raw} not found.")
        with clio.lock:
            job["polls"] += 1
            if not job["done"] and job["polls"] > clio.pending_polls:
                clio.finish(job)
        self._send(200, {
            "job_id": int(raw), "collection_id": clio.collection_id, "status": job["status"],
            "phase": None, "processed_files": len(job["files"]) if job["done"] else 0,
            "total_files": len(job["files"]), "progress_percent": 100.0 if job["done"] else 0.0,
            "failed_files": job["failed_files"], "error": job["error"],
            "started_at": None, "completed_at": None,
        })

    def _list(self, query):
        clio = self.clio
        needle = (query.get("name_contains") or [""])[0].lower()
        limit = int((query.get("limit") or ["100"])[0])
        offset = int((query.get("offset") or ["0"])[0])
        with clio.lock:
            if clio.bump_on_offset == offset and clio.bump_times > 0:
                clio.bump_times -= 1
                clio.corpus += 1      # someone added a document while the walk was under way
        rows = [{"document_id": d["document_id"], "filename": name, "file_type": name.rsplit(".", 1)[-1],
                 "bytes": d["bytes"], "pages": 1, "chunks": 1, "uploaded": None, "sensitivity": None}
                for name, d in sorted(clio.documents.items()) if needle in name.lower()]
        page = rows[offset:offset + limit]
        end = offset + len(page)
        self._send(200, {
            "collection_id": clio.collection_id, "corpus_version": f"v{clio.corpus}",
            "total_matching": len(rows), "returned": len(page), "offset": offset,
            "next_offset": end if end < len(rows) else None, "documents": page,
        })

    def _find(self, document_id: str):
        for name, document in self.clio.documents.items():
            if document["document_id"] == document_id:
                return name, document
        return None, None

    def _text(self, document_id: str, query):
        name, document = self._find(document_id)
        if document is None:
            return self._error(404, "document_not_found", f"Document '{document_id}' not found.")
        limit = int((query.get("max_chars") or ["40000"])[0])
        text = document["text"][:limit]
        chunks = [{"chunk_id": f"{document_id}-0", "page_number": 1, "chunk_index": 0, "text": text,
                   "instruction_text": None}] if text else []
        self._send(200, {
            "collection_id": self.clio.collection_id, "document_id": document_id, "filename": name,
            "total_chunks_in_document": len(chunks), "chunks": chunks, "total_chars": len(text),
            "truncated": len(document["text"]) > limit, "sensitivity": None,
        })

    def _search(self):
        clio = self.clio
        body = json.loads(self._body() or b"{}")
        with clio.lock:
            clio.search_bodies.append(body)
        # As the real server does: an empty list is no filter at all.
        wanted = set((body.get("filters") or {}).get("document_ids") or [])
        words = body.get("query", "").lower().split()
        results = []
        for name, document in sorted(clio.documents.items()):
            if wanted and document["document_id"] not in wanted and not document.get("ignores_filter"):
                continue
            if not document.get("searchable", True):
                continue
            if all(word in document["text"].lower() for word in words):
                results.append({
                    "rank": len(results) + 1, "document_id": document["document_id"], "chunk_id": None,
                    "filename": name, "page_number": 1, "similarity_score": 1.0,
                    "excerpt": document["text"][:200], "source_format": None, "sensitivity": None,
                    "instruction_text": None, "superseded_by": None,
                })
        self._send(200, {
            "query": body.get("query"), "collection_id": clio.collection_id, "mode": body.get("mode", "auto"),
            "corpus_version": f"v{clio.corpus}", "total_results": len(results),
            "results": results[: body.get("top_k", 8)], "structured_tables": [],
        })
