"""Curated entity registry: typed canonical entities, alias resolution, and text matching.

Loads a generic curated list of known entities (JSON, YAML, or CSV) with:
  - ``id`` (or ``entity_id``): stable identifier (auto-slugified from canonical_name if omitted)
  - ``canonical_name`` (or ``name``): display label (e.g. "Limerick Generating Station")
  - ``type`` (or ``entity_type``): category (e.g. "plant", "utility", "person", "project")
  - ``aliases``: alternative names/abbreviations (e.g. ["Limerick", "LGS"])
  - ``metadata``: optional extra key/value attributes

Matching merges aliases into a single canonical ``entity_id`` so "Limerick",
"LGS", and "Limerick Generating Station" become one typed entity in the graph
and in entity-boosted retrieval.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from services.entity_graph import normalize_entity

_SLUG_RE = re.compile(r"[^a-z0-9:_-]+")
_SHORT_ACRONYM_RE = re.compile(r"^[A-Z0-9][A-Z0-9/_-]{1,4}$")


def slugify_entity_id(raw: str) -> str:
    """Turn a name or raw ID into a stable lowercase identifier."""
    slug = _SLUG_RE.sub("-", str(raw).strip().lower()).strip("-")
    if not slug:
        raise ValueError(f"Cannot derive entity_id from {raw!r}")
    return slug[:120]


def normalize_registry_entries(raw: Any) -> List[Dict[str, Any]]:
    """Validate and normalize a list of raw entity dicts into canonical rows."""
    if isinstance(raw, dict):
        if "entities" in raw and isinstance(raw["entities"], list):
            items = raw["entities"]
        else:
            raise ValueError("Registry object must contain an 'entities' list")
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError("Registry payload must be a list of entities or {'entities': [...]}")

    out: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Registry entry #{idx + 1} must be an object")
        canonical = str(
            item.get("canonical_name") or item.get("name") or item.get("label") or ""
        ).strip()
        if not canonical:
            raise ValueError(f"Registry entry #{idx + 1} is missing 'canonical_name'")

        raw_id = item.get("id") or item.get("entity_id")
        entity_id = slugify_entity_id(raw_id) if raw_id else slugify_entity_id(canonical)
        if entity_id in seen_ids:
            raise ValueError(f"Duplicate entity_id {entity_id!r} in registry payload")
        seen_ids.add(entity_id)

        entity_type = str(
            item.get("type") or item.get("entity_type") or "entity"
        ).strip().lower() or "entity"

        raw_aliases = item.get("aliases") or []
        if isinstance(raw_aliases, str):
            raw_aliases = [p.strip() for p in re.split(r"[|;]", raw_aliases) if p.strip()]
        elif not isinstance(raw_aliases, (list, tuple)):
            raise ValueError(f"Registry entry {entity_id!r}: 'aliases' must be a list of strings")

        aliases: List[str] = []
        seen_alias_low: Set[str] = {canonical.lower()}
        for a in raw_aliases:
            s = str(a).strip()
            if not s or s.lower() in seen_alias_low:
                continue
            seen_alias_low.add(s.lower())
            aliases.append(s)

        meta = item.get("metadata")
        if meta is None:
            meta = {}
        elif not isinstance(meta, dict):
            raise ValueError(f"Registry entry {entity_id!r}: 'metadata' must be an object")

        out.append({
            "entity_id": entity_id,
            "canonical_name": canonical,
            "entity_type": entity_type,
            "aliases": aliases,
            "metadata": dict(meta),
        })
    return out


def parse_registry_text(content: str, fmt: str = "json") -> List[Dict[str, Any]]:
    """Parse JSON, YAML, or CSV registry text into normalized entity entries."""
    kind = (fmt or "json").strip().lower().lstrip(".")
    if kind == "json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON registry: {e}") from e
        return normalize_registry_entries(data)

    if kind in ("yaml", "yml"):
        import yaml
        try:
            data = yaml.safe_load(content)
        except yaml.YAMLError as e:
            raise ValueError(f"Invalid YAML registry: {e}") from e
        return normalize_registry_entries(data)

    if kind == "csv":
        reader = csv.DictReader(io.StringIO(content))
        if not reader.fieldnames:
            raise ValueError("CSV registry has no header row")
        reserved = {"id", "entity_id", "canonical_name", "name", "label", "type", "entity_type", "aliases"}
        rows: List[Dict[str, Any]] = []
        for row in reader:
            cleaned = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
            if not any(cleaned.values()):
                continue
            extra = {k: v for k, v in cleaned.items() if k not in reserved and v != ""}
            entry: Dict[str, Any] = {
                "id": cleaned.get("id") or cleaned.get("entity_id") or None,
                "canonical_name": cleaned.get("canonical_name") or cleaned.get("name") or cleaned.get("label") or "",
                "type": cleaned.get("type") or cleaned.get("entity_type") or "entity",
                "aliases": cleaned.get("aliases") or "",
                "metadata": extra,
            }
            rows.append(entry)
        return normalize_registry_entries(rows)

    raise ValueError(f"Unsupported registry format {fmt!r}; use json, yaml, or csv")


class EntityRegistry:
    """In-memory matcher and resolver built from curated registry rows."""

    def __init__(self, entries: Iterable[Dict[str, Any]]):
        self.entities: Dict[str, Dict[str, Any]] = {}
        # Lowercase exact alias -> entity_id
        self._exact_lookup: Dict[str, str] = {}
        # Heuristic-normalized alias -> entity_id
        self._norm_lookup: Dict[str, str] = {}
        # Case-sensitive short acronyms (e.g. "LGS", "ION") -> entity_id
        self._cs_terms: Dict[str, str] = {}
        # Case-insensitive terms -> entity_id
        self._ci_terms: Dict[str, str] = {}

        for entry in entries:
            canonical = str(
                entry.get("canonical_name") or entry.get("name") or entry.get("label") or ""
            ).strip()
            raw_id = entry.get("entity_id") or entry.get("id")
            eid = str(raw_id).strip().lower() if raw_id else slugify_entity_id(canonical)
            etype = str(entry.get("entity_type") or entry.get("type") or "entity").strip().lower() or "entity"
            aliases = list(entry.get("aliases") or [])
            self.entities[eid] = {
                "entity_id": eid,
                "canonical_name": canonical,
                "entity_type": etype,
                "aliases": aliases,
                "metadata": dict(entry.get("metadata") or {}),
            }
            self._exact_lookup[eid.lower()] = eid
            all_forms = [canonical, *aliases]
            for form in all_forms:
                f = str(form).strip()
                if not f:
                    continue
                low = f.lower()
                self._exact_lookup.setdefault(low, eid)
                norm = normalize_entity(f)
                if norm:
                    self._norm_lookup.setdefault(norm, eid)
                # Short ALL-CAPS acronyms (2-5 chars like LGS, INL, ION) match
                # case-sensitively in free text so they don't collide with
                # lowercase English words.
                if _SHORT_ACRONYM_RE.match(f) and any(c.isalpha() for c in f):
                    self._cs_terms.setdefault(f, eid)
                else:
                    self._ci_terms.setdefault(low, eid)

        self._cs_pattern = self._compile_pattern(self._cs_terms.keys(), ignore_case=False)
        self._ci_pattern = self._compile_pattern(self._ci_terms.keys(), ignore_case=True)

    @staticmethod
    def _compile_pattern(terms: Iterable[str], *, ignore_case: bool) -> Optional["re.Pattern[str]"]:
        ordered = sorted({t for t in terms if len(t) >= 2}, key=lambda s: (-len(s), s))
        if not ordered:
            return None
        alts = "|".join(re.escape(t) for t in ordered)
        flags = re.IGNORECASE if ignore_case else 0
        return re.compile(rf"(?<![A-Za-z0-9])(?:{alts})(?![A-Za-z0-9])", flags)

    def __len__(self) -> int:
        return len(self.entities)

    def __bool__(self) -> bool:
        return bool(self.entities)

    def get(self, entity_id: str) -> Optional[Dict[str, Any]]:
        return self.entities.get(entity_id)

    def resolve_alias(self, term: str) -> Optional[str]:
        """Resolve an entity ID, canonical name, or alias to its canonical entity_id."""
        if not term:
            return None
        raw = str(term).strip()
        if raw in self.entities:
            return raw
        low = raw.lower()
        if low in self._exact_lookup:
            return self._exact_lookup[low]
        norm = normalize_entity(raw)
        if norm and norm in self._norm_lookup:
            return self._norm_lookup[norm]
        return None

    def match_text(self, text: str) -> List[str]:
        """Find all canonical entity_ids mentioned in ``text``, ordered by first occurrence."""
        if not text or not self.entities:
            return []
        hits: List[Tuple[int, str]] = []
        if self._ci_pattern is not None:
            for m in self._ci_pattern.finditer(text):
                eid = self._ci_terms.get(m.group(0).lower())
                if eid:
                    hits.append((m.start(), eid))
        if self._cs_pattern is not None:
            for m in self._cs_pattern.finditer(text):
                eid = self._cs_terms.get(m.group(0))
                if eid:
                    hits.append((m.start(), eid))
        if not hits:
            return []
        hits.sort(key=lambda pair: pair[0])
        seen: Set[str] = set()
        ordered: List[str] = []
        for _, eid in hits:
            if eid not in seen:
                seen.add(eid)
                ordered.append(eid)
        return ordered
