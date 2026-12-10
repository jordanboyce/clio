"""Links between a collection's own documents, read from the documents.

A set of Markdown notes, a docs site or a folder of job descriptions already
says how its files relate: ``[Engineering Manager](engineering-manager.md)``,
``[[Head of Security]]``, ``<a href="policy-4.html">``, or front matter such
as ``reports_to: Director of Engineering``. Those are written facts, so they
are read by fixed rules and never by a model, as the rest of a source's
record is (see docs/RESEARCH.md, "Why you can trust what it shows").

Three kinds of link are kept, each with the section it was written in:

* ``link``      a Markdown link or an HTML anchor to a relative path;
* ``wiki``      a ``[[Title]]`` link, as Obsidian and many wikis write them;
* ``property``  a front-matter value, with its key as the relation.

``match_links`` then points each one at the document of the collection it
names, by file name (folder uploads flatten ``a/b.md`` to ``a_b.md``), by
title, or by an ``aliases`` entry. A link that names nothing here is kept
unmatched: the Library shows it as a link to something not in the
collection. A front-matter key counts as a relation only once one of its
values names a document; until then ``location: Remote`` is a property and
nothing more.

The front matter is read by a small parser of its own rather than a YAML
library: it needs only keys, strings and lists, and a YAML loader expands
aliases, which in a file anyone can upload is a way to exhaust memory.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

MAX_FRONT_MATTER_CHARS = 16_000
MAX_PROPERTIES = 60
MAX_LIST_ITEMS = 40
MAX_VALUE_CHARS = 300
MAX_LINKS_PER_DOCUMENT = 500

# Front-matter keys that describe the document itself, not a relation.
TITLE_KEYS = ("title",)
AUTHOR_KEYS = ("authors", "author")
DATE_KEYS = ("date", "published", "created", "year")
SUMMARY_KEYS = ("description", "summary", "abstract")
ALIAS_KEYS = ("aliases", "alias")
_SELF_KEYS = set(TITLE_KEYS + AUTHOR_KEYS + DATE_KEYS + SUMMARY_KEYS + ALIAS_KEYS) | {
    "id", "slug", "permalink", "layout", "draft", "weight", "updated", "modified", "lastmod", "template"}

# Formats whose text is read for Markdown links; HTML is read from the file.
MARKDOWN_FORMATS = {"md", "markdown", "mdx"}
HTML_FORMATS = {"html", "htm", "xhtml"}
# Tried after a link written without one ("[[x]]" aside, "see manager").
_LINK_EXTENSIONS = (".md", ".markdown", ".mdx", ".html", ".htm", ".txt")


# ── front matter ────────────────────────────────────────────────────────

_FENCE_RE = re.compile(r"\A﻿?[ \t]*(---|\+\+\+)[ \t]*\r?\n")


def _scalar(raw: str) -> Optional[str]:
    """One value: quotes removed, a trailing comment dropped, empty → None."""
    value = raw.strip()
    if not value:
        return None
    if value[0] in "\"'" and len(value) >= 2 and value[-1] == value[0]:
        value = value[1:-1]
        value = value.replace('\\"', '"') if raw.strip()[0] == '"' else value.replace("''", "'")
    else:
        value = re.sub(r"\s+#.*$", "", value).strip()
    if value in ("", "~", "null", "Null", "NULL"):
        return None
    return value[:MAX_VALUE_CHARS]


def _flow_list(raw: str) -> List[str]:
    """``[a, "b, c", d]`` → ``["a", "b, c", "d"]``; ``[[x]]`` stays one wiki link."""
    inner = raw.strip()[1:-1]
    items, current, quote, depth = [], "", None, 0
    for ch in inner:
        if quote:
            current += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            current += ch
        elif ch == "[":
            depth += 1
            current += ch
        elif ch == "]":
            depth -= 1
            current += ch
        elif ch == "," and depth == 0:
            items.append(current)
            current = ""
        else:
            current += ch
    items.append(current)
    return [v for v in (_scalar(i) for i in items) if v][:MAX_LIST_ITEMS]


def _value(raw: str):
    stripped = raw.strip()
    # "[[Director]]" is a wiki link, not a list holding a list.
    if stripped.startswith("[") and stripped.endswith("]") and not stripped.startswith("[["):
        return _flow_list(stripped)
    return _scalar(stripped)


def split_front_matter(text: str) -> Tuple[Dict[str, object], str]:
    """``(properties, body)``. Properties are ``{key: str | [str]}``; a text
    without front matter (or with front matter this parser cannot read
    safely) gives ``({}, text)``. YAML ``---`` and TOML ``+++`` fences are
    read; nested maps are skipped, keys are lowercased."""
    text = text or ""
    opening = _FENCE_RE.match(text)
    if not opening:
        return {}, text
    fence = opening.group(1)
    rest = text[opening.end():]
    closing = re.search(rf"^[ \t]*(?:{re.escape(fence)}|\.\.\.)[ \t]*$", rest[:MAX_FRONT_MATTER_CHARS + 10],
                        re.MULTILINE)
    if not closing:
        return {}, text
    block, body = rest[:closing.start()], rest[closing.end():].lstrip("\r\n")
    sep = "=" if fence == "+++" else ":"
    props: Dict[str, object] = {}
    key: Optional[str] = None
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s*(.*)$", line) or re.match(r"^-\s+(.*)$", line)
        if item and key is not None:
            value = _scalar(item.group(1))
            current = props.get(key)
            if value and isinstance(current, list) and len(current) < MAX_LIST_ITEMS:
                current.append(value)
            continue
        if line[:1].isspace():
            continue  # a nested map's lines: not read
        match = re.match(rf"^([A-Za-z_][\w .-]{{0,60}}?)\s*{sep}\s*(.*)$", line)
        if not match:
            key = None
            continue
        key = match.group(1).strip().lower().replace(" ", "_")
        raw = match.group(2)
        if len(props) >= MAX_PROPERTIES and key not in props:
            key = None
            continue
        if raw.strip() in ("", "|", ">", "|-", ">-"):
            props[key] = []  # a list (or a block scalar, left empty) follows
        else:
            props[key] = _value(raw)
    props = {k: v for k, v in props.items() if v not in (None, [], "")}
    return props, body


# ── links in the text ───────────────────────────────────────────────────

_CODE_FENCE_RE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", re.MULTILINE | re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
# [text](target "title") — not ![image](...)
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\[\]\n]{0,300})\]\(\s*<?([^()\s<>]+(?:\([^()\s]*\))?)>?(?:\s+[\"'(][^)\n]*)?\)")
# [label]: target  (a reference definition)
_MD_REF_DEF_RE = re.compile(r"^[ \t]{0,3}\[([^\]\n]{1,200})\]:[ \t]*<?(\S+?)>?(?:[ \t]+.*)?$", re.MULTILINE)
# [[Target]], [[Target|shown]], [[Target#Heading]] — not ![[embed]]
_WIKI_RE = re.compile(r"(?<!!)\[\[([^\[\]\n|#]{1,200})(?:#[^\[\]\n|]*)?(?:\|([^\[\]\n]{0,200}))?\]\]")
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def is_internal(target: str) -> bool:
    """A relative path to another file: no scheme (http:, mailto:), not an
    anchor in the same page, not protocol-relative."""
    target = (target or "").strip()
    return bool(target) and not target.startswith(("#", "//", "?")) and not _SCHEME_RE.match(target)


def _without_code(text: str) -> str:
    return _INLINE_CODE_RE.sub(" ", _CODE_FENCE_RE.sub(" ", text))


def links_from_markdown(pages: Dict[int, str]) -> List[dict]:
    """Relative Markdown links and wiki links, in page order."""
    out: List[dict] = []
    for page in sorted(pages):
        text = _without_code(pages[page] or "")
        if page == min(pages):
            _, text = split_front_matter(text)
        for label, target in _MD_LINK_RE.findall(text):
            if is_internal(target):
                out.append({"kind": "link", "target": target.strip(), "label": label.strip() or None,
                            "page_number": page})
        for label, target in _MD_REF_DEF_RE.findall(text):
            if is_internal(target):
                out.append({"kind": "link", "target": target.strip(), "label": label.strip() or None,
                            "page_number": page})
        for target, shown in _WIKI_RE.findall(text):
            out.append({"kind": "wiki", "target": target.strip(), "label": (shown or "").strip() or None,
                        "page_number": page})
    return out


def links_from_html(data: bytes) -> List[dict]:
    """Relative ``<a href>`` links of an HTML file (the indexed text has lost them)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(data, "html.parser")
    out = []
    for anchor in soup.find_all("a", href=True):
        target = str(anchor.get("href") or "").strip()
        if is_internal(target):
            label = " ".join(anchor.get_text(" ", strip=True).split())[:300] or None
            out.append({"kind": "link", "target": target, "label": label, "page_number": None})
    return out


def property_links(properties: Dict[str, object]) -> List[dict]:
    """Each front-matter value that could name another document, as a link
    whose relation is its key. Matching decides which do."""
    out = []
    for key, value in properties.items():
        if key in _SELF_KEYS:
            continue
        for item in (value if isinstance(value, list) else [value]):
            item = str(item or "").strip()
            if item and len(item) <= 200:
                out.append({"kind": "property", "relation": key, "target": item, "label": None,
                            "page_number": None})
    return out


def document_links(pages: Dict[int, str], fmt: Optional[str], properties: Dict[str, object],
                   html: Optional[bytes] = None) -> List[dict]:
    """Every link one document writes, de-duplicated, capped."""
    fmt = (fmt or "").lower()
    found: List[dict] = property_links(properties)
    if fmt in MARKDOWN_FORMATS:
        found += links_from_markdown(pages)
    elif fmt in HTML_FORMATS and html:
        found += links_from_html(html)
    seen, out = set(), []
    for entry in found:
        key = (entry["kind"], entry.get("relation"), _link_key(entry["target"], entry["kind"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
        if len(out) >= MAX_LINKS_PER_DOCUMENT:
            break
    return out


# ── matching ────────────────────────────────────────────────────────────

def slug(text: str) -> str:
    """``Engineering Manager, Platform`` → ``engineering-manager-platform``."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _wiki_target(value: str) -> Optional[str]:
    match = re.fullmatch(r"\s*\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]\s*", value or "")
    return match.group(1).strip() if match else None


def _path_parts(target: str) -> List[str]:
    """``../roles/Manager%20One.md#duties`` → ``["roles", "manager one.md"]``."""
    path = unquote(re.split(r"[?#]", target, maxsplit=1)[0]).replace("\\", "/")
    return [p.lower() for p in PurePosixPath(path).parts if p not in ("", ".", "..", "/")]


def _link_key(target: str, kind: str) -> str:
    if kind == "link":
        return "/".join(_path_parts(target))
    return slug(_wiki_target(target) or target)


class _Index:
    """The collection's documents, looked up by file name, title and alias."""

    def __init__(self, documents: Iterable[dict], records: Dict[str, dict]):
        self.names: Dict[str, List[Tuple[str, str]]] = {}   # basename → [(document_id, flattened name)]
        self.slugs: Dict[str, List[str]] = {}               # title / stem / alias slug → [document_id]
        self.stems: List[Tuple[str, str]] = []              # (lowercase stem, document_id), for flattened names
        for doc in documents:
            did = doc["document_id"]
            name = str(doc.get("filename") or "").lower()
            if not name:
                continue
            self.names.setdefault(name, []).append((did, name))
            original = Path(str(doc.get("source_path") or "")).name.lower()
            if original and original != name and doc.get("source_type") != "url":
                self.names.setdefault(original, []).append((did, name))
            stem = slug(Path(name).stem)
            self.stems.append((Path(name).stem, did))
            record = records.get(did) or {}
            orig_name = str(record.get("original_filename") or "").lower()
            if orig_name and orig_name != name:
                self.names.setdefault(orig_name, []).append((did, orig_name))
                self.stems.append((Path(orig_name).stem, did))
            keys = {stem, slug(record.get("title") or "")}
            if orig_name:
                keys.add(slug(Path(orig_name).stem))
            report_num = (record.get("details") or {}).get("report_number")
            if report_num:
                keys.add(slug(str(report_num)))
            props = record.get("properties") or {}
            for alias_key in ALIAS_KEYS:
                aliases = props.get(alias_key)
                for alias in (aliases if isinstance(aliases, list) else [aliases] if aliases else []):
                    keys.add(slug(alias))
            for key in keys - {""}:
                self.slugs.setdefault(key, [])
                if did not in self.slugs[key]:
                    self.slugs[key].append(did)

    def by_path(self, target: str, source: str) -> Tuple[Optional[str], Optional[str]]:
        parts = _path_parts(target)
        if not parts:
            return None, None
        base = parts[-1]
        bases = [base] if Path(base).suffix else [base + ext for ext in _LINK_EXTENSIONS] + [base]
        if target.rstrip().endswith("/"):
            bases = [f"{base}_index{ext}" for ext in (".md", ".html")] + [base + ext for ext in _LINK_EXTENSIONS]
        for name in bases:
            candidates = [c for c in self.names.get(name, []) if c[0] != source]
            # A folder upload stored "roles/manager.md" as "roles_manager.md".
            candidates += [(did, flat) for key, entries in self.names.items() if key.endswith("_" + name)
                           for did, flat in entries if did != source and (did, flat) not in candidates]
            if not candidates:
                continue
            if len(candidates) > 1:
                # The one whose stored name carries more of the written path.
                written = "_".join(parts[:-1] + [name])
                candidates.sort(key=lambda c: (not c[1].endswith(written), len(c[1]), c[1]))
                return candidates[0][0], f"file name {name} (one of {len(candidates)} with that name)"
            return candidates[0][0], f"file name {name}"
        # An extensionless link to a page: "../security" for security.md, or a title.
        return self.by_title(Path(base).stem, source, reason="path names its title")

    def by_title(self, text: str, source: str, reason: str = "same title",
                 folders: bool = True) -> Tuple[Optional[str], Optional[str]]:
        """``folders``: also accept a file whose name ends with this one after
        a flattened folder ("roles_head-of-security.md" for [[Head of
        Security]]). Only for links, which name a file; a front-matter value
        such as ``department: Security`` must name a document exactly."""
        key = slug(text)
        if not key:
            return None, None
        found = [d for d in self.slugs.get(key, []) if d != source]
        if not found and folders:
            found = sorted({d for stem, d in self.stems
                            if "_" in stem and slug(stem.rsplit("_", 1)[1]) == key and d != source})
        if len(found) == 1:
            return found[0], reason
        if found:
            return sorted(found)[0], f"{reason} (one of {len(found)})"
        return None, None


def match_links(store, documents: List[dict]) -> int:
    """Point every link at the document it names. ``documents`` are those a
    link may reach: the collection's visible ones, papers or not. Returns how
    many links matched."""
    records = store.get_papers([d["document_id"] for d in documents])
    index = _Index(documents, records)
    visible = {d["document_id"] for d in documents}
    updates: Dict[int, tuple] = {}
    matched = 0
    for link in store.list_links():
        if link["document_id"] not in visible:
            target, reason = None, None
        elif link["kind"] == "link":
            target, reason = index.by_path(link["target"], link["document_id"])
        elif link["kind"] == "wiki":
            target, reason = index.by_title(link["target"], link["document_id"])
        else:
            wiki = _wiki_target(link["target"])
            target, reason = index.by_title(wiki or link["target"], link["document_id"],
                                            reason="front matter names its title", folders=bool(wiki))
        matched += bool(target)
        if (target, reason) != (link.get("matched_document_id"), link.get("match_reason")):
            updates[link["id"]] = (target, reason)
    store.set_link_matches(updates)
    return matched


# ── reading the result ──────────────────────────────────────────────────

def relation_keys(links: Iterable[dict]) -> set:
    """Front-matter keys at least one of whose values names a document."""
    return {link["relation"] for link in links
            if link["kind"] == "property" and link.get("matched_document_id")}


def is_written_link(link: dict, relations: set) -> bool:
    """A link the source makes: every Markdown, HTML and wiki link, and the
    front-matter values of keys that are relations (``reports_to``). Others
    (``location: Remote``) are properties of the source, not links."""
    if link["kind"] != "property":
        return True
    return link.get("relation") in relations or _wiki_target(link["target"]) is not None


def written_links(links: Iterable[dict], visible: set) -> List[dict]:
    """The links visible sources make, each pointing at a visible document or
    at nothing, with ``relation`` set to what the edge says. Rows of a source
    since deleted, and pointers at one, are left out here rather than trusted
    to have been swept."""
    rows = []
    for link in links:
        if link["document_id"] not in visible:
            continue
        link = dict(link)
        if link.get("matched_document_id") not in visible:
            link["matched_document_id"], link["match_reason"] = None, None
        rows.append(link)
    relations = relation_keys(rows)
    out = []
    for link in rows:
        if is_written_link(link, relations):
            link["says"] = relation_label(link)
            # A path or wiki link to nothing here is a broken link; a
            # front-matter value naming something absent ("VP of
            # Technology") only names what the collection does not hold.
            link["missing_file"] = not link.get("matched_document_id") and link["kind"] != "property"
            out.append(link)
    return out


def link_counts(written: Iterable[dict]) -> Dict[str, Dict[str, int]]:
    """Per document: ``links_out`` (distinct documents and missing targets it
    links to), ``linked_from`` (distinct sources linking to it) and
    ``missing_files`` (its links to files not in the collection)."""
    out_targets: Dict[str, set] = {}
    in_sources: Dict[str, set] = {}
    missing: Dict[str, int] = {}
    for link in written:
        source, target = link["document_id"], link.get("matched_document_id")
        out_targets.setdefault(source, set()).add(target or ("?", _link_key(link["target"], link["kind"])))
        if target:
            in_sources.setdefault(target, set()).add(source)
        elif link.get("missing_file"):
            missing[source] = missing.get(source, 0) + 1
    return {
        "links_out": {k: len(v) for k, v in out_targets.items()},
        "linked_from": {k: len(v) for k, v in in_sources.items()},
        "missing_files": missing,
    }


def relation_label(link: dict) -> str:
    """What the edge says: ``links to``, or the key as words (``reports to``)."""
    if link["kind"] == "property":
        return str(link.get("relation") or "").replace("_", " ").replace("-", " ").strip() or "names"
    return "links to"


def links_of(store, document_id: str, linkable: List[dict], visible: set) -> dict:
    """One source's links to and from the collection's other documents.

    ``links_to``: what it links to, each with what the link says ("links to",
    "reports to") and the document it names, or none when the file is not
    here (``missing_file``) or nothing has that name. ``linked_from``: who
    links to it. Titles come from each document's record, else its file name.
    Only documents in ``visible`` count, on either end."""
    written = written_links(store.list_links(), visible)
    records = store.get_papers(list(visible))
    names = {d["document_id"]: d.get("filename") for d in linkable}

    def name(did: Optional[str]) -> Optional[str]:
        return ((records.get(did) or {}).get("title") or names.get(did)) if did else None

    def row(link: dict, other: Optional[str]) -> dict:
        return {"id": link["id"], "kind": link["kind"], "says": link["says"], "relation": link.get("relation"),
                "target": link["target"], "label": link.get("label"), "page": link.get("page_number"),
                "document_id": other, "title": name(other), "filename": names.get(other),
                "reason": link.get("match_reason"), "missing_file": bool(link.get("missing_file"))}

    return {
        "links_to": [row(link, link.get("matched_document_id")) for link in written
                     if link["document_id"] == document_id],
        "linked_from": [row(link, link["document_id"]) for link in written
                        if link.get("matched_document_id") == document_id],
    }
