"""Standard-library-only HTTP client for Clio's versioned App API (/api/v1)."""

from __future__ import annotations

import json
import mimetypes
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional


class ClioApiError(RuntimeError):
    """Raised when Clio's /api/v1 returns an HTTP error or an upload job fails."""


class ClioV1Client:
    """Minimal client scoped to a registered Clio App API key (/api/v1)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        ca_bundle: Optional[str] = None,
        timeout: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        if not self.base_url.endswith("/api/v1"):
            self.base_url = f"{self.base_url}/api/v1"
        self.api_key = api_key
        self.timeout = timeout
        self._ssl_ctx: Optional[ssl.SSLContext] = None
        if ca_bundle:
            self._ssl_ctx = ssl.create_default_context(cafile=ca_bundle)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[bytes] = None,
        content_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/{path.lstrip('/')}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": "clio-doc-sync/1.0",
        }
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise ClioApiError(f"HTTP {exc.code} on {method} {path}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ClioApiError(f"Connection error on {method} {path}: {exc.reason}") from exc

    def me(self) -> Dict[str, Any]:
        """Confirm credentials and allowed collections."""
        return self._request("GET", "/me")

    def upload_document(self, collection_id: str, filename: str, content: bytes) -> Dict[str, Any]:
        """Upload or replace a single document via multipart/form-data."""
        boundary = f"----ClioSyncBoundary{uuid.uuid4().hex}"
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
        parts = [
            f"--{boundary}\r\n".encode("utf-8"),
            (
                f'Content-Disposition: form-data; name="files"; filename="{safe_name}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8"),
            content,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ]
        payload = b"".join(parts)
        return self._request(
            "POST",
            f"/collections/{urllib.parse.quote(collection_id, safe='')}/documents",
            body=payload,
            content_type=f"multipart/form-data; boundary={boundary}",
        )

    def get_job(self, job_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/jobs/{urllib.parse.quote(job_id, safe='')}")

    def wait_for_job(self, job_id: str, *, poll_seconds: float = 1.0, max_wait: float = 300.0) -> Dict[str, Any]:
        deadline = time.monotonic() + max_wait
        while True:
            job = self.get_job(job_id)
            status = str(job.get("status") or "").lower()
            if status in ("completed", "done"):
                return job
            if status in ("failed", "cancelled", "error"):
                raise ClioApiError(f"Indexing job {job_id} ended with status={status}: {job}")
            if time.monotonic() >= deadline:
                raise ClioApiError(f"Timed out waiting for indexing job {job_id} (last status={status})")
            time.sleep(poll_seconds)
