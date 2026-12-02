"""A stand-in for an Ollama server, so browser tests get the answer they expect.

Clio reaches it through OLLAMA_BASE_URL exactly as it would a real daemon:
``/api/tags`` and ``/api/show`` to list the model, ``/api/chat`` streamed or
not. A test scripts an answer for a question before asking it:

    stub.script("when must equipment be returned", "Within five working days {cite:five working days}.")

``{cite:<words>}`` becomes ``[Source N]``, where N is the first passage in the
prompt whose file name or text contains those words, so a scripted answer
cites the right source whatever order retrieval returned. A question with no
script gets ``DEFAULT_ANSWER``; any other call (suggested questions, query
rewriting) gets an empty JSON list, which Clio reads as "nothing to suggest".

Every chat request is kept, so a test can check what the model was shown.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional

MODEL = "stub"
DEFAULT_ANSWER = "The sources do not say."

_SOURCE_HEADER = re.compile(r"\[Source (\d+): ([^\]\n]*?)(?:, page [^\]\n]*)?\]\n(.*?)(?=\n\n---\n\n|\Z)", re.S)
_CITE = re.compile(r"\{cite:([^}]+)\}")


def passages(prompt: str) -> List[dict]:
    """The numbered passages in a prompt: {"n", "filename", "text"}."""
    return [{"n": int(m.group(1)), "filename": m.group(2).strip(), "text": m.group(3)}
            for m in _SOURCE_HEADER.finditer(prompt)]


def fill(answer: str, prompt: str) -> str:
    found = passages(prompt)

    def cite(match):
        words = match.group(1).strip().lower()
        for p in found:
            if words in p["filename"].lower() or words in p["text"].lower():
                return f"[Source {p['n']}]"
        return "[Source 99]"  # nothing matched: a citation the answer check will refuse

    return _CITE.sub(cite, answer)


class StubModel:
    def __init__(self):
        self._scripts: Dict[str, str] = {}
        self.requests: List[dict] = []
        self._lock = threading.Lock()
        self._server: Optional[ThreadingHTTPServer] = None

    # ── what tests use ────────────────────────────────────────────────────
    def script(self, question_words: str, answer: str) -> None:
        """Answer any question containing ``question_words`` (case-insensitive) with ``answer``."""
        with self._lock:
            self._scripts[question_words.lower()] = answer

    def chats_about(self, question_words: str) -> List[dict]:
        """The answer turns whose question contained these words, oldest first
        (not the follow-up suggestions, whose prompt repeats the question)."""
        with self._lock:
            return [r for r in self.requests
                    if r["answer_turn"] and question_words.lower() in r["question"].lower()]

    # ── serving ───────────────────────────────────────────────────────────
    def start(self) -> str:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def _json(self, body, status=200):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.startswith("/api/tags"):
                    return self._json({"models": [{"name": MODEL, "model": MODEL, "size": 1,
                                                   "capabilities": ["completion"],
                                                   "details": {"family": "stub", "parameter_size": "1B"}}]})
                if self.path.startswith("/api/version"):
                    return self._json({"version": "0.0.0-stub"})
                return self._json({"error": "not found"}, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path.startswith("/api/show"):
                    return self._json({"capabilities": ["completion"], "model_info": {}, "details": {}})
                if self.path.startswith("/api/chat"):
                    return self._chat(body)
                return self._json({"error": "not found"}, 404)

            def _chat(self, body):
                messages = body.get("messages") or []
                prompt = "\n\n".join(str(m.get("content") or "") for m in messages)
                users = [str(m.get("content") or "") for m in messages if m.get("role") == "user"]
                question = users[-1] if users else ""
                answer = stub._answer(question, prompt)
                with stub._lock:
                    stub.requests.append({"question": question, "prompt": prompt, "answer": answer,
                                          "stream": bool(body.get("stream")),
                                          "answer_turn": _is_answer_turn(prompt)})
                if not body.get("stream"):
                    return self._json({"model": MODEL, "message": {"role": "assistant", "content": answer},
                                       "done": True, "prompt_eval_count": len(prompt) // 4,
                                       "eval_count": len(answer) // 4, "done_reason": "stop"})
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for piece in re.findall(r"\S+\s*", answer) or [answer]:
                    self.wfile.write((json.dumps({"model": MODEL, "message": {"role": "assistant", "content": piece},
                                                  "done": False}) + "\n").encode())
                self.wfile.write((json.dumps({"model": MODEL, "message": {"role": "assistant", "content": ""},
                                              "done": True, "done_reason": "stop",
                                              "prompt_eval_count": len(prompt) // 4,
                                              "eval_count": len(answer) // 4}) + "\n").encode())

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def _answer(self, question: str, prompt: str) -> str:
        # Not an answer turn (suggested questions, query rewriting): nothing to add.
        if not _is_answer_turn(prompt):
            return "[]"
        q = question.lower()
        with self._lock:
            scripts = list(self._scripts.items())
        # The longest matching key wins, so a specific script beats a general one.
        for words, answer in sorted(scripts, key=lambda kv: -len(kv[0])):
            if words in q:
                return fill(answer, prompt)
        return DEFAULT_ANSWER


def _is_answer_turn(prompt: str) -> bool:
    """An answer turn carries the retrieved passages; nothing else Clio asks does."""
    return "RETRIEVED CONTEXT" in prompt
