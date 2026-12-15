"""Source adapters for Day-2 enterprise document repositories.

All adapters use Python's standard library only and yield SourceRecord objects
with stable keys, version tokens, and lazy byte fetchers so unchanged documents
never download or re-upload.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence

DEFAULT_EXTENSIONS = frozenset({
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".tsv",
    ".md", ".markdown", ".txt", ".rst", ".html", ".htm", ".xml", ".json", ".yaml", ".yml",
})


@dataclass
class SourceRecord:
    """A single document discovered in an upstream enterprise repository."""

    key: str               # Stable unique path/ID within the upstream source
    filename: str          # Filename Clio will store and display
    version_token: str     # Cheap change token (ETag, mtime+size, page version)
    fetch_bytes: Callable[[], bytes]
    source_url: str = ""


def _http_json(
    url: str,
    *,
    headers: Optional[dict] = None,
    data: Optional[bytes] = None,
    method: str = "GET",
    timeout: int = 30,
    ssl_ctx: Optional[ssl.SSLContext] = None,
) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_bytes(
    url: str,
    *,
    headers: Optional[dict] = None,
    timeout: int = 60,
    ssl_ctx: Optional[ssl.SSLContext] = None,
) -> bytes:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
        return resp.read()


class FolderAdapter:
    """Sync from a local folder, SMB network share, or QMS export drop
    (MasterControl, Windchill, Arena, Enovia, SharePoint synced drive)."""

    name = "folder"

    def __init__(
        self,
        root_dir: str,
        *,
        extensions: Optional[Sequence[str]] = None,
        recursive: bool = True,
    ) -> None:
        self.root = Path(root_dir).resolve()
        self.extensions = frozenset(e.lower() for e in (extensions or DEFAULT_EXTENSIONS))
        self.recursive = recursive

    def list_records(self) -> List[SourceRecord]:
        if not self.root.is_dir():
            raise FileNotFoundError(f"Source directory does not exist: {self.root}")
        iterator: Iterable[Path] = self.root.rglob("*") if self.recursive else self.root.glob("*")
        records: List[SourceRecord] = []
        for path in sorted(iterator):
            if not path.is_file():
                continue
            # Skip Office lock files, hidden dotfiles, and temp files.
            if path.name.startswith(("~$", ".")) or path.suffix.lower() in (".tmp", ".bak", ".part"):
                continue
            if self.extensions and path.suffix.lower() not in self.extensions:
                continue
            rel = path.relative_to(self.root).as_posix()
            st = path.stat()
            version = f"{st.st_size}:{st.st_mtime_ns}"
            records.append(SourceRecord(
                key=rel,
                filename=path.name,
                version_token=version,
                fetch_bytes=lambda p=path: p.read_bytes(),
                source_url=path.as_uri(),
            ))
        return records


class SharePointAdapter:
    """Sync a SharePoint Online / OneDrive document library via Microsoft Graph.

    Supports either a pre-minted bearer token (``access_token``) or OAuth2
    client-credentials (``tenant_id``, ``client_id``, ``client_secret``).
    """

    name = "sharepoint"

    def __init__(
        self,
        *,
        drive_id: str,
        folder_path: str = "",
        access_token: str = "",
        tenant_id: str = "",
        client_id: str = "",
        client_secret: str = "",
        graph_base_url: str = "https://graph.microsoft.com/v1.0",
        token_url: str = "",
        extensions: Optional[Sequence[str]] = None,
        ca_bundle: Optional[str] = None,
    ) -> None:
        self.drive_id = drive_id
        self.folder_path = folder_path.strip("/")
        self._access_token = access_token
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.graph_base_url = graph_base_url.rstrip("/")
        self.token_url = token_url
        self.extensions = frozenset(e.lower() for e in (extensions or DEFAULT_EXTENSIONS))
        self._ssl_ctx = ssl.create_default_context(cafile=ca_bundle) if ca_bundle else None

    def _token(self) -> str:
        if self._access_token:
            return self._access_token
        if not (self.tenant_id and self.client_id and self.client_secret):
            raise ValueError("SharePointAdapter requires access_token or tenant_id + client_id + client_secret")
        url = self.token_url or f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token"
        body = urllib.parse.urlencode({
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        }).encode("utf-8")
        tok = _http_json(
            url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=body,
            method="POST",
            ssl_ctx=self._ssl_ctx,
        )
        self._access_token = tok["access_token"]
        return self._access_token

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._token()}", "Accept": "application/json"}

    def _children_url(self, subpath: str) -> str:
        did = urllib.parse.quote(self.drive_id, safe="")
        if subpath:
            enc = urllib.parse.quote(subpath.strip("/"), safe="/")
            return f"{self.graph_base_url}/drives/{did}/root:/{enc}:/children"
        return f"{self.graph_base_url}/drives/{did}/root/children"

    def _walk(self, subpath: str, out: List[SourceRecord]) -> None:
        url: Optional[str] = self._children_url(subpath)
        while url:
            data = _http_json(url, headers=self._headers(), ssl_ctx=self._ssl_ctx)
            for item in data.get("value") or []:
                name = str(item.get("name") or "")
                if not name or name.startswith(("~$", ".")):
                    continue
                item_rel = f"{subpath}/{name}".strip("/")
                if "folder" in item:
                    self._walk(item_rel, out)
                    continue
                if "file" not in item:
                    continue
                ext = os.path.splitext(name)[1].lower()
                if self.extensions and ext not in self.extensions:
                    continue
                item_id = str(item.get("id") or item_rel)
                etag = str(item.get("eTag") or item.get("cTag") or item.get("lastModifiedDateTime") or "")
                download_url = item.get("@microsoft.graph.downloadUrl") or (
                    f"{self.graph_base_url}/drives/{urllib.parse.quote(self.drive_id, safe='')}"
                    f"/items/{urllib.parse.quote(item_id, safe='')}/content"
                )
                use_auth = "@microsoft.graph.downloadUrl" not in item

                def _fetch(u: str = download_url, auth: bool = use_auth) -> bytes:
                    return _http_bytes(u, headers=self._headers() if auth else {}, ssl_ctx=self._ssl_ctx)

                out.append(SourceRecord(
                    key=f"sp:{item_id}:{item_rel}",
                    filename=name,
                    version_token=etag,
                    fetch_bytes=_fetch,
                    source_url=str(item.get("webUrl") or ""),
                ))
            url = data.get("@odata.nextLink")

    def list_records(self) -> List[SourceRecord]:
        records: List[SourceRecord] = []
        self._walk(self.folder_path, records)
        return records


def _html_to_markdown(raw_html: str) -> str:
    """Convert Confluence storage XHTML to clean, readable Markdown (stdlib only)."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw_html, flags=re.IGNORECASE | re.DOTALL)
    for level in range(1, 7):
        text = re.sub(
            rf"<h{level}[^>]*>(.*?)</h{level}>",
            lambda m, lv=level: f"\n\n{'#' * lv} {m.group(1).strip()}\n\n",
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    text = re.sub(r"<li[^>]*>(.*?)</li>", r"\n- \1", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<(?:p|div|tr|br)\b[^>]*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<(?:td|th)\b[^>]*>", " | ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip() + "\n"


class ConfluenceAdapter:
    """Sync pages from a Confluence Server, Data Center, or Cloud space."""

    name = "confluence"

    def __init__(
        self,
        *,
        base_url: str,
        space_key: str,
        bearer_token: str = "",
        email: str = "",
        api_token: str = "",
        ca_bundle: Optional[str] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.space_key = space_key
        self.bearer_token = bearer_token
        self.email = email
        self.api_token = api_token
        self._ssl_ctx = ssl.create_default_context(cafile=ca_bundle) if ca_bundle else None

    def _headers(self) -> dict:
        if self.bearer_token:
            return {"Authorization": f"Bearer {self.bearer_token}", "Accept": "application/json"}
        if self.email and self.api_token:
            creds = base64.b64encode(f"{self.email}:{self.api_token}".encode("utf-8")).decode("ascii")
            return {"Authorization": f"Basic {creds}", "Accept": "application/json"}
        raise ValueError("ConfluenceAdapter requires bearer_token or email + api_token")

    def list_records(self) -> List[SourceRecord]:
        records: List[SourceRecord] = []
        start = 0
        limit = 50
        while True:
            params = urllib.parse.urlencode({
                "spaceKey": self.space_key,
                "type": "page",
                "status": "current",
                "expand": "body.storage,version",
                "limit": limit,
                "start": start,
            })
            url = f"{self.base_url}/rest/api/content?{params}"
            data = _http_json(url, headers=self._headers(), ssl_ctx=self._ssl_ctx)
            results = data.get("results") or []
            for page in results:
                pid = str(page.get("id") or "")
                title = str(page.get("title") or f"page-{pid}")
                ver = str((page.get("version") or {}).get("number") or "1")
                when = str((page.get("version") or {}).get("when") or "")
                body_html = (((page.get("body") or {}).get("storage") or {}).get("value")) or ""
                safe_title = re.sub(r"[^\w.\- ]+", "_", title).strip()[:100] or f"page-{pid}"
                filename = f"{safe_title}.md"
                web_link = ((page.get("_links") or {}).get("webui")) or ""
                source_url = f"{self.base_url}{web_link}" if web_link.startswith("/") else web_link

                def _render(
                    t: str = title,
                    sk: str = self.space_key,
                    v: str = ver,
                    w: str = when,
                    u: str = source_url,
                    h: str = body_html,
                ) -> bytes:
                    header = (
                        f"---\n"
                        f"title: {t}\n"
                        f"space: {sk}\n"
                        f"confluence_version: {v}\n"
                        f"updated_at: {w}\n"
                        f"source_url: {u}\n"
                        f"---\n\n"
                        f"# {t}\n\n"
                    )
                    return (header + _html_to_markdown(h)).encode("utf-8")

                records.append(SourceRecord(
                    key=f"confluence:{self.space_key}:{pid}",
                    filename=filename,
                    version_token=f"v{ver}:{when}",
                    fetch_bytes=_render,
                    source_url=source_url,
                ))
            if len(results) < limit:
                break
            start += limit
        return records


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
