"""Works, renditions, source roles, CSL-JSON records, and named Export Profiles.

Everything here lives inside each collection's ``metadata.db`` (tables
``static_works``, ``static_work_renditions``, ``static_export_profiles``) so
curated bibliographic records, stable work IDs, rendition groupings, custom
program fields, and export profiles travel cleanly with backups and bundles
without adding a single global setting to ``config.py``.

Site-agnostic by design: program-specific fields come from each profile's
``custom_schema`` and expected anchor works come from ``expected_works``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from services.custom_metadata import normalize_key
from services.sqlite_utils import sqlite_connect
from services.static_export.common import BROWSER_DTYPES, StaticExportError

ROLES = ("report", "plan", "presentation", "email", "letter", "briefing", "dataset", "appendix", "other")
ROLE_POLICIES = ("publish_full", "facts_only", "exclude")
PII_POLICIES = ("block", "redact", "off")
RENDITION_POLICIES = ("canonical_only", "all_grouped")
CUSTOM_FIELD_TYPES = ("string", "string_list", "enum", "ordered_enum", "date", "number")
CUSTOM_FIELD_ROLES = ("sector", "group", "stage", "tag", "label")
_ISO_DATE_RE = re.compile(
    r"^(\d{4})(?:-(\d{2})(?:-(\d{2})(?:[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?)?)?$"
)

DEFAULT_ROLE_POLICY: Dict[str, str] = {
    "report": "publish_full",
    "plan": "publish_full",
    "presentation": "publish_full",
    "briefing": "publish_full",
    "dataset": "publish_full",
    "appendix": "publish_full",
    "other": "publish_full",
    "letter": "exclude",
    "email": "facts_only",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS static_export_profiles (
    name TEXT PRIMARY KEY,
    version TEXT NOT NULL DEFAULT '1.0.0',
    config_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS static_works (
    work_id TEXT PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'report',
    record_json TEXT NOT NULL,
    field_status_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS static_work_renditions (
    document_id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL,
    rendition_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'native_pdf',
    revision TEXT,
    is_canonical INTEGER NOT NULL DEFAULT 0,
    public_url TEXT
);
CREATE INDEX IF NOT EXISTS idx_static_renditions_work ON static_work_renditions(work_id);
"""

# Generic report-number pattern (site-agnostic: matches INL-RPT-22-70543,
# INL/EXT-23-12345, NUREG-1234, ORNL/TM-2024/101, PNNL-34567, SAND2024-0012, etc.).
_REPORT_NUM_RE = re.compile(
    r"\b([A-Z]{2,8}(?:[-/][A-Z]{2,6})?[-/]\d{2,4}[-/]\d{3,6}(?:[-/][A-Z0-9]+)?|[A-Z]{3,8}[-/]\d{4,6})\b"
)
_COPY_SUFFIX_RE = re.compile(
    r"(?:\s*\((?:variant\s*\d+|source\s+docx|scanned|copy|draft|final|\d+)\)"
    r"|~[0-9a-f]{4,16}"
    r"|[\s._-]+(?:rev(?:ision)?[\s._-]*(?:[A-Za-z]{1,2}|\d+(?:\.\d+)*)|v\d+(?:\.\d+)*))$",
    re.I,
)
_REV_EXTRACT_RE = re.compile(
    r"(?:^|[\s._(-])(?:rev(?:ision)?\.?[\s._-]*([A-Za-z]{1,2}|\d+(?:\.\d+)*)|v(\d+(?:\.\d+)*))\b",
    re.I,
)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
_OSTI_RE = re.compile(r"\bOSTI(?:\s*(?:ID|#|:))?\s*[:#]?\s*(\d{6,9})\b", re.I)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_MILESTONE_RE = re.compile(r"\b(M[1-5][A-Z0-9]{1,4}-\d{2}[A-Z0-9-]+)\b")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db_path(collection_id: str) -> Path:
    from services.collection_service import collection_service

    return collection_service.get_indexes_path(collection_id) / "metadata.db"


def _ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)


def safe_work_id(raw: str) -> str:
    """Deterministic filesystem-safe work ID."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-.")
    return cleaned[:96] or "work"


def profile_sha256(profile: Dict[str, Any]) -> str:
    """Canonical SHA-256 over the semantic fields of an export profile."""
    canonical = {k: v for k, v in profile.items() if k not in ("updated_at", "sha256")}
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def default_profile(name: str = "default") -> Dict[str, Any]:
    p: Dict[str, Any] = {
        "name": name,
        "version": "1.0.0",
        "role_policy": dict(DEFAULT_ROLE_POLICY),
        "pii_policy": "block",
        "rendition_policy": "canonical_only",
        "custom_schema": {},
        "required_fields": ["title", "role"],
        "expected_works": [],
        "site_url": None,
        "files_base_url": None,
        "browser_dtype": "fp16",
    }
    p["sha256"] = profile_sha256(p)
    return p


def _is_populated(value: Any) -> bool:
    """True when a custom metadata value holds at least one non-empty entry."""
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(float(value))
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(_is_populated(item) for item in value)
    if isinstance(value, dict):
        return bool(value)
    return True


def _is_valid_iso_date(text: str) -> bool:
    m = _ISO_DATE_RE.match(text.strip())
    if not m:
        return False
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else 1
    day = int(m.group(3)) if m.group(3) else 1
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def validate_custom_schema(raw_schema: Any) -> Dict[str, Dict[str, Any]]:
    """Validate and normalize an Export Profile's ``custom_schema`` mapping.

    Keys are normalized through ``services.custom_metadata.normalize_key``.
    Backwards-compatible with empty ``{}``, legacy ``type="integer"`` (mapped to
    ``"number"``), legacy ``enum`` lists (mapped to ``values``), ``required_for``,
    and ``description``.
    """
    if raw_schema is None or raw_schema == {}:
        return {}
    if not isinstance(raw_schema, dict):
        raise StaticExportError("custom_schema must be an object mapping metadata keys to field specs.", "option")

    validated: Dict[str, Dict[str, Any]] = {}
    for raw_key, raw_spec in raw_schema.items():
        try:
            key = normalize_key(raw_key)
        except ValueError as e:
            raise StaticExportError(str(e), "option") from e
        if key in validated:
            raise StaticExportError(f"Duplicate custom_schema key '{key}' after normalization.", "option")
        if not isinstance(raw_spec, dict):
            raise StaticExportError(f"custom_schema['{key}'] must be an object.", "option")

        raw_type = raw_spec.get("type", "string")
        if not isinstance(raw_type, str) or not raw_type.strip():
            raise StaticExportError(
                f"custom_schema['{key}'].type must be one of {', '.join(CUSTOM_FIELD_TYPES)}.", "option"
            )
        ftype = raw_type.strip().lower()
        if ftype == "integer":
            ftype = "number"
        if ftype not in CUSTOM_FIELD_TYPES:
            raise StaticExportError(
                f"custom_schema['{key}'].type '{raw_type}' must be one of {', '.join(CUSTOM_FIELD_TYPES)}.",
                "option",
            )

        spec: Dict[str, Any] = {"type": ftype}

        raw_values = raw_spec.get("values")
        if raw_values is None and "enum" in raw_spec:
            raw_values = raw_spec.get("enum")
        if raw_values is not None:
            if not isinstance(raw_values, (list, tuple)):
                raise StaticExportError(
                    f"custom_schema['{key}'].values must be an ordered list of strings.", "option"
                )
            seen_vals: set[str] = set()
            clean_values: List[str] = []
            for item in raw_values:
                if not isinstance(item, str) or not item.strip():
                    raise StaticExportError(
                        f"custom_schema['{key}'].values entries must be non-empty strings.", "option"
                    )
                val_s = item.strip()
                norm = val_s.lower()
                if norm not in seen_vals:
                    seen_vals.add(norm)
                    clean_values.append(val_s)
            if ftype in ("enum", "ordered_enum") and not clean_values:
                raise StaticExportError(
                    f"custom_schema['{key}'].values must be a non-empty list of strings for type '{ftype}'.",
                    "option",
                )
            if clean_values:
                spec["values"] = clean_values
        elif ftype in ("enum", "ordered_enum"):
            raise StaticExportError(
                f"custom_schema['{key}'].values is required when type is '{ftype}'.", "option"
            )

        raw_labels = raw_spec.get("labels")
        if raw_labels is not None:
            if not isinstance(raw_labels, dict):
                raise StaticExportError(
                    f"custom_schema['{key}'].labels must be an object mapping values to display labels.", "option"
                )
            clean_labels: Dict[str, str] = {}
            for lk, lv in raw_labels.items():
                if not isinstance(lk, str) or not lk.strip() or not isinstance(lv, str) or not lv.strip():
                    raise StaticExportError(
                        f"custom_schema['{key}'].labels must map non-empty strings to non-empty strings.",
                        "option",
                    )
                clean_labels[lk.strip()] = lv.strip()
            if clean_labels:
                spec["labels"] = {k: clean_labels[k] for k in sorted(clean_labels.keys())}

        raw_role = raw_spec.get("role")
        if raw_role is not None and raw_role != "":
            if not isinstance(raw_role, str) or raw_role.strip().lower() not in CUSTOM_FIELD_ROLES:
                raise StaticExportError(
                    f"custom_schema['{key}'].role '{raw_role}' must be one of {', '.join(CUSTOM_FIELD_ROLES)}.",
                    "option",
                )
            spec["role"] = raw_role.strip().lower()

        raw_req_for = raw_spec.get("required_for")
        if raw_req_for is not None:
            if not isinstance(raw_req_for, (list, tuple)):
                raise StaticExportError(f"custom_schema['{key}'].required_for must be a list of roles.", "option")
            req_roles: List[str] = []
            for r in raw_req_for:
                rs = str(r).strip()
                if not rs:
                    continue
                if rs not in ROLES:
                    raise StaticExportError(
                        f"Unknown role '{rs}' in custom_schema['{key}'].required_for. Must be one of {', '.join(ROLES)}.",
                        "option",
                    )
                req_roles.append(rs)
            spec["required_for"] = sorted(set(req_roles))

        raw_desc = raw_spec.get("description")
        if raw_desc is not None:
            if not isinstance(raw_desc, str):
                raise StaticExportError(f"custom_schema['{key}'].description must be a string.", "option")
            if raw_desc.strip():
                spec["description"] = raw_desc.strip()

        validated[key] = spec

    return {k: validated[k] for k in sorted(validated.keys())}


def validate_custom_value(value: Any, spec: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """Validate a populated custom metadata value against its ``custom_schema`` spec.

    Returns ``(is_valid, reason_if_invalid)``.
    """
    ftype = spec.get("type", "string")
    allowed = spec.get("values")
    allowed_set = set(allowed) if allowed else None

    if ftype in ("enum", "ordered_enum"):
        if not allowed_set:
            return False, "no allowed values declared"
        items = list(value) if isinstance(value, (list, tuple)) else [value]
        if not items:
            return False, "empty value"
        for item in items:
            if not isinstance(item, str) or item.strip() not in allowed_set:
                return False, f"value {item!r} not in allowed values"
        return True, None

    if ftype == "string":
        if not isinstance(value, str) or not value.strip():
            return False, "expected a non-empty string"
        if allowed_set is not None and value.strip() not in allowed_set:
            return False, f"value {value!r} not in allowed values"
        return True, None

    if ftype == "string_list":
        items = list(value) if isinstance(value, (list, tuple)) else [value]
        if not items:
            return False, "expected a non-empty list of strings"
        for item in items:
            if not isinstance(item, str) or not item.strip():
                return False, "list entries must be non-empty strings"
            if allowed_set is not None and item.strip() not in allowed_set:
                return False, f"value {item!r} not in allowed values"
        return True, None

    if ftype == "number":
        if isinstance(value, bool):
            return False, "expected a number, got boolean"
        if isinstance(value, (int, float)):
            return (True, None) if math.isfinite(float(value)) else (False, "number must be finite")
        if isinstance(value, str):
            try:
                num = float(value.strip())
            except ValueError:
                return False, f"value {value!r} is not a valid number"
            return (True, None) if math.isfinite(num) else (False, "number must be finite")
        return False, "expected a number"

    if ftype == "date":
        if not isinstance(value, str) or not _is_valid_iso_date(value):
            return False, f"value {value!r} is not a valid ISO-8601 date"
        return True, None

    return True, None


def compute_field_coverage(
    works: Sequence[Dict[str, Any]],
    custom_schema: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute deterministic per-field metadata coverage over published works.

    Covers every custom metadata key present on published works plus every key
    declared in ``custom_schema``. Zero timestamps; sorted keys for byte-identical
    exports.
    """
    schema = validate_custom_schema(custom_schema or {})
    total_works = len(works)

    all_keys = set(schema.keys())
    for w in works:
        for k in (w.get("custom") or {}).keys():
            all_keys.add(k)

    fields: Dict[str, Dict[str, Any]] = {}
    for key in sorted(all_keys):
        spec = schema.get(key)
        populated = 0
        distinct_norm: set[str] = set()
        invalid_values = 0

        for w in works:
            val = (w.get("custom") or {}).get(key)
            if not _is_populated(val):
                continue
            populated += 1
            if isinstance(val, (list, tuple)):
                for item in val:
                    if _is_populated(item):
                        distinct_norm.add(str(item).strip().lower())
            else:
                distinct_norm.add(str(val).strip().lower())
            if spec is not None:
                ok, _ = validate_custom_value(val, spec)
                if not ok:
                    invalid_values += 1

        coverage = round(populated / total_works, 4) if total_works > 0 else 0.0
        entry: Dict[str, Any] = {
            "populated": populated,
            "coverage": coverage,
            "distinct_values": len(distinct_norm),
        }
        if spec is not None:
            entry["type"] = spec["type"]
            if spec.get("role"):
                entry["role"] = spec["role"]
            if spec.get("values"):
                entry["ordered_values"] = list(spec["values"])
            if spec.get("labels"):
                entry["labels"] = dict(spec["labels"])
            entry["invalid_values"] = invalid_values
        else:
            entry["invalid_values"] = 0
        fields[key] = entry

    return {
        "total_works": total_works,
        "fields": fields,
    }


def _validate_profile(data: Dict[str, Any], name: str) -> Dict[str, Any]:
    base = default_profile(name)
    out = {**base, **{k: v for k, v in (data or {}).items() if v is not None}}
    out["name"] = safe_work_id(name)
    out["version"] = str(out.get("version") or "1.0.0").strip()
    role_policy = dict(DEFAULT_ROLE_POLICY)
    for role, pol in (out.get("role_policy") or {}).items():
        if role not in ROLES:
            raise StaticExportError(f"Unknown source role '{role}'. Must be one of {', '.join(ROLES)}.", "option")
        if pol not in ROLE_POLICIES:
            raise StaticExportError(f"Unknown role policy '{pol}'. Must be one of {', '.join(ROLE_POLICIES)}.", "option")
        role_policy[role] = pol
    out["role_policy"] = role_policy
    if out["pii_policy"] not in PII_POLICIES:
        raise StaticExportError(f"pii_policy must be one of {', '.join(PII_POLICIES)}.", "option")
    if out["rendition_policy"] not in RENDITION_POLICIES:
        raise StaticExportError(f"rendition_policy must be one of {', '.join(RENDITION_POLICIES)}.", "option")
    if out["browser_dtype"] not in BROWSER_DTYPES:
        raise StaticExportError(f"browser_dtype must be one of {', '.join(BROWSER_DTYPES)}.", "option")
    req_fields: set[str] = set()
    for raw_f in out.get("required_fields") or []:
        fs = str(raw_f).strip()
        if not fs:
            continue
        if fs.startswith("custom."):
            ck = fs.split(".", 1)[1]
            try:
                fs = f"custom.{normalize_key(ck)}"
            except ValueError as e:
                raise StaticExportError(str(e), "option") from e
        req_fields.add(fs)
    out["required_fields"] = sorted(req_fields)
    out["expected_works"] = sorted({safe_work_id(str(w)) for w in (out.get("expected_works") or []) if str(w).strip()})
    out["custom_schema"] = validate_custom_schema(out.get("custom_schema"))
    out["sha256"] = profile_sha256(out)
    return out


def save_profile(collection_id: str, name: str, data: Dict[str, Any], *, actor: str = "operator") -> Dict[str, Any]:
    from services import audit

    validated = _validate_profile(data, name)
    path = _db_path(collection_id)
    if not path.exists():
        raise StaticExportError(f"Collection '{collection_id}' has no index database.", "not_found")
    now = _now()
    with sqlite_connect(path) as conn:
        _ensure(conn)
        conn.execute(
            """INSERT INTO static_export_profiles (name, version, config_json, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET
                   version = excluded.version,
                   config_json = excluded.config_json,
                   updated_at = excluded.updated_at""",
            (validated["name"], validated["version"], json.dumps(validated, sort_keys=True), now),
        )
        conn.commit()
    audit.record("collection.static_profile_saved", actor=actor, collection_id=collection_id,
                 detail={"profile": validated["name"], "version": validated["version"], "sha256": validated["sha256"]})
    return validated


def load_profile(collection_id: str, name: Optional[str] = None) -> Dict[str, Any]:
    path = _db_path(collection_id)
    if not path.exists():
        return default_profile(name or "default")
    with sqlite_connect(path) as conn:
        conn.row_factory = sqlite3.Row
        _ensure(conn)
        if name:
            row = conn.execute("SELECT config_json FROM static_export_profiles WHERE name = ?", (name,)).fetchone()
        else:
            row = conn.execute("SELECT config_json FROM static_export_profiles ORDER BY name LIMIT 1").fetchone()
    if not row:
        return default_profile(name or "default")
    loaded = json.loads(row["config_json"])
    return _validate_profile(loaded, loaded.get("name") or name or "default")


def list_profiles(collection_id: str) -> List[Dict[str, Any]]:
    path = _db_path(collection_id)
    if not path.exists():
        return []
    with sqlite_connect(path) as conn:
        conn.row_factory = sqlite3.Row
        _ensure(conn)
        rows = conn.execute("SELECT config_json FROM static_export_profiles ORDER BY name").fetchall()
    out = []
    for r in rows:
        d = json.loads(r["config_json"])
        out.append(_validate_profile(d, d.get("name") or "default"))
    return out


# ── Role, Work & Rendition Auto-Detection ────────────────────────────────────

def suggest_role(filename: str, sample_text: str = "") -> str:
    """Deterministic role suggestion from filename, extension, and header cues."""
    low = (filename or "").lower()
    ext = Path(low).suffix
    if ext in (".eml", ".msg") or re.match(r"^(?:mail\s*-|re_|fw_|fwd_|email[\s_-])", low):
        return "email"
    if re.search(r"(?:^|[\s._-])(?:from:\s*\S+@|sent:\s*\w+day|subject:\s*.+\n)", sample_text[:500], re.I):
        return "email"
    if ext in (".pptx", ".ppt", ".key") or "presentation" in low or "slides" in low:
        return "presentation"
    if ext in (".csv", ".tsv", ".xlsx", ".xls"):
        return "dataset"
    if re.search(r"\b(?:ccn[\s_-]?\d*|cover[\s_-]?letter|transmittal|letter)\b", low):
        return "letter"
    if re.search(r"\b(?:program[\s_-]?plan|technical[\s_-]?plan|work[\s_-]?plan|roadmap)\b", low):
        return "plan"
    if re.search(r"\b(?:briefing|fact[\s_-]?sheet|executive[\s_-]?brief|summary[\s_-]?sheet)\b", low):
        return "briefing"
    if re.search(r"\b(?:appendix|annex|attachment)\b", low):
        return "appendix"
    if _REPORT_NUM_RE.search(filename or "") or ext in (".pdf", ".docx", ".doc", ".md"):
        return "report"
    return "other"


def _rendition_kind(filename: str) -> str:
    low = (filename or "").lower()
    ext = Path(low).suffix
    if "(source docx)" in low or ext in (".docx", ".doc"):
        return "source_docx"
    if "scanned" in low or "ocr" in low:
        return "scanned_pdf"
    if ext == ".pdf":
        return "native_pdf"
    if ext in (".pptx", ".ppt"):
        return "presentation"
    if ext in (".csv", ".xlsx", ".xls"):
        return "dataset"
    if ext in (".eml", ".msg"):
        return "email"
    return ext.lstrip(".") or "file"


def _canonical_priority(doc: Dict[str, Any]) -> Tuple[int, int, int, str]:
    """Higher tuple wins as canonical rendition when curator hasn't pinned one."""
    fname = doc.get("filename") or ""
    low = fname.lower()
    kind = _rendition_kind(fname)
    kind_rank = {"native_pdf": 5, "source_docx": 3, "scanned_pdf": 2, "presentation": 4, "dataset": 4}.get(kind, 1)
    is_variant = 0 if ("(variant" in low or "~" in low or "copy" in low) else 1
    pages = int(doc.get("num_pages") or doc.get("pages") or 0)
    return (is_variant, kind_rank, pages, fname)


def _derive_work_key(filename: str) -> Tuple[str, Optional[str]]:
    """Return ``(work_id, extracted_report_number)`` from a filename."""
    base = os.path.basename(filename or "")
    stem = Path(base).stem
    m = _REPORT_NUM_RE.search(stem.upper())
    if m:
        num = m.group(1)
        return safe_work_id(num.replace("/", "-")), num
    # Strip trailing copy/variant/revision suffixes repeatedly.
    stripped = stem
    for _ in range(3):
        nxt = _COPY_SUFFIX_RE.sub("", stripped).strip()
        if nxt == stripped:
            break
        stripped = nxt
    return safe_work_id(stripped or stem), None


def _extract_revision(filename: str) -> Optional[str]:
    m = _REV_EXTRACT_RE.search(Path(filename or "").stem)
    if not m:
        return None
    val = m.group(1) or m.group(2)
    return f"Rev. {val.upper()}" if val else None


def _role_to_csl_and_schema_org(role: str) -> Tuple[str, str]:
    mapping = {
        "report": ("report", "Report"),
        "plan": ("report", "Report"),
        "presentation": ("speech", "PresentationDigitalDocument"),
        "briefing": ("report", "Report"),
        "dataset": ("dataset", "Dataset"),
        "email": ("personal_communication", "Message"),
        "letter": ("personal_communication", "Message"),
        "appendix": ("report", "Report"),
        "other": ("document", "CreativeWork"),
    }
    return mapping.get(role, ("document", "CreativeWork"))


def _parse_authors(raw_authors: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if isinstance(raw_authors, str):
        try:
            raw_authors = json.loads(raw_authors)
        except ValueError:
            raw_authors = [a.strip() for a in raw_authors.split(";") if a.strip()]
    for a in raw_authors or []:
        if isinstance(a, dict):
            entry = {k: v for k, v in a.items() if v}
            if entry:
                out.append(entry)
        elif isinstance(a, str) and a.strip():
            s = a.strip()
            if "," in s:
                fam, giv = [p.strip() for p in s.split(",", 1)]
                out.append({"family": fam, "given": giv})
            elif " " in s:
                parts = s.rsplit(" ", 1)
                out.append({"given": parts[0], "family": parts[1]})
            else:
                out.append({"literal": s})
    return out


def resolve_works_and_renditions(
    collection_id: str,
    documents: Sequence[Dict[str, Any]],
    *,
    conn: Optional[sqlite3.Connection] = None,
    first_pages: Optional[Dict[str, str]] = None,
    papers: Optional[Dict[str, Dict[str, Any]]] = None,
    links: Optional[Dict[str, Optional[str]]] = None,
    custom_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
    """Group documents into canonical Works & Renditions, merging saved curator
    edits with deterministic pre-fill suggestions and canonical document metadata.

    Returns ``(works, renditions, doc_id_to_work_id)``.
    """
    first_pages = first_pages or {}
    papers = papers or {}
    links = links or {}
    custom_metadata = custom_metadata or {}
    prof = profile or load_profile(collection_id)

    saved_works: Dict[str, Dict[str, Any]] = {}
    saved_rends: Dict[str, Dict[str, Any]] = {}
    if conn is not None:
        try:
            for r in conn.execute("SELECT * FROM static_works").fetchall():
                d = dict(r)
                saved_works[d["work_id"]] = {
                    "role": d["role"],
                    "record": json.loads(d["record_json"]),
                    "field_status": json.loads(d["field_status_json"]),
                }
            for r in conn.execute("SELECT * FROM static_work_renditions").fetchall():
                d = dict(r)
                saved_rends[d["document_id"]] = d
        except sqlite3.OperationalError:
            pass

    groups: Dict[str, List[Dict[str, Any]]] = {}
    extracted_nums: Dict[str, Optional[str]] = {}
    doc_to_work: Dict[str, str] = {}

    for doc in sorted(documents, key=lambda d: (d.get("filename") or "", d["document_id"])):
        did = doc["document_id"]
        saved_r = saved_rends.get(did)
        if saved_r and saved_r.get("work_id"):
            wid = safe_work_id(saved_r["work_id"])
            num = _derive_work_key(doc.get("filename") or "")[1]
        else:
            wid, num = _derive_work_key(doc.get("filename") or "")
        groups.setdefault(wid, []).append(doc)
        if num and wid not in extracted_nums:
            extracted_nums[wid] = num
        doc_to_work[did] = wid

    works: List[Dict[str, Any]] = []
    renditions: List[Dict[str, Any]] = []

    for wid in sorted(groups.keys()):
        group_docs = groups[wid]
        # Pick canonical rendition: curator-pinned wins, else highest priority.
        pinned = [d for d in group_docs if (saved_rends.get(d["document_id"]) or {}).get("is_canonical")]
        canonical_doc = pinned[0] if pinned else max(group_docs, key=_canonical_priority)
        canonical_did = canonical_doc["document_id"]

        work_rends: List[Dict[str, Any]] = []
        canonical_rend_id = ""
        for doc in sorted(group_docs, key=lambda d: (d["document_id"] != canonical_did, d.get("filename") or "", d["document_id"])):
            did = doc["document_id"]
            sr = saved_rends.get(did) or {}
            rend_id = sr.get("rendition_id") or ("rend-" + hashlib.sha256(did.encode("utf-8")).hexdigest()[:10])
            is_can = did == canonical_did
            if is_can:
                canonical_rend_id = rend_id
            rend_entry = {
                "id": rend_id,
                "work_id": wid,
                "document_id": did,
                "filename": doc.get("filename") or did,
                "kind": sr.get("kind") or _rendition_kind(doc.get("filename") or ""),
                "revision": sr.get("revision") or _extract_revision(doc.get("filename") or ""),
                "is_canonical": is_can,
                "pages": int(doc.get("num_pages") or doc.get("pages") or 0),
                "sha256": doc.get("file_hash") or hashlib.sha256(did.encode("utf-8")).hexdigest(),
                "public_url": sr.get("public_url") or links.get(did),
            }
            work_rends.append(rend_entry)

        # Build pre-filled CSL-JSON record from Library paper + first page + filename.
        paper = papers.get(canonical_did) or {}
        details = {}
        if paper.get("details"):
            try:
                details = json.loads(paper["details"]) if isinstance(paper["details"], str) else dict(paper["details"])
            except ValueError:
                details = {}
        page1 = first_pages.get(canonical_did) or ""
        sw = saved_works.get(wid) or {}
        saved_rec = sw.get("record") or {}
        saved_status = sw.get("field_status") or {}

        role = sw.get("role") or suggest_role(canonical_doc.get("filename") or "", page1)
        csl_type, schema_org_type = _role_to_csl_and_schema_org(role)

        # Extract bibliographic hints from paper + first page
        title = saved_rec.get("title") or paper.get("title") or Path(canonical_doc.get("filename") or wid).stem.replace("_", " ").replace("-", " ")
        authors = _parse_authors(saved_rec.get("author") or paper.get("authors"))
        year = None
        if saved_rec.get("issued"):
            issued = saved_rec["issued"]
        else:
            yr = paper.get("year")
            if not yr:
                ym = re.search(r"-(20\d{2}|19\d{2})-", canonical_doc.get("filename") or "") or _YEAR_RE.search(page1[:600])
                yr = int(ym.group(1)) if ym else None
            if not yr and extracted_nums.get(wid):
                m2 = re.search(r"-(\d{2})-\d{4,6}", extracted_nums[wid])
                if m2:
                    yr = 2000 + int(m2.group(1))
            year = int(yr) if yr else None
            issued = {"date-parts": [[year]]} if year else None

        doi_m = _DOI_RE.search(page1[:2000])
        osti_m = _OSTI_RE.search(page1[:2000])
        ms_m = _MILESTONE_RE.search((canonical_doc.get("filename") or "") + "\n" + page1[:2000])

        doc_custom_raw = custom_metadata.get(canonical_did) or {}
        saved_custom_raw = saved_rec.get("custom") or {}
        doc_custom: Dict[str, Any] = {}
        for rk, rv in doc_custom_raw.items():
            try:
                nk = normalize_key(rk)
            except ValueError:
                nk = str(rk)
            if _is_populated(rv):
                doc_custom[nk] = list(rv) if isinstance(rv, (list, tuple)) else rv
        saved_custom: Dict[str, Any] = {}
        for rk, rv in saved_custom_raw.items():
            try:
                nk = normalize_key(rk)
            except ValueError:
                nk = str(rk)
            if _is_populated(rv):
                saved_custom[nk] = list(rv) if isinstance(rv, (list, tuple)) else rv

        custom_fields: Dict[str, Any] = {**doc_custom, **saved_custom}
        custom_schema = prof.get("custom_schema") or {}
        if "milestone_id" in custom_schema and not _is_populated(custom_fields.get("milestone_id")) and ms_m:
            custom_fields["milestone_id"] = ms_m.group(1)
        if "fiscal_year" in custom_schema and not _is_populated(custom_fields.get("fiscal_year")) and year:
            custom_fields["fiscal_year"] = year
        custom_fields = {k: custom_fields[k] for k in sorted(custom_fields.keys())}

        # Resolve superseded_by to work_id if the canonical doc is superseded
        sup_doc_id = canonical_doc.get("superseded_by")
        sup_work_id = doc_to_work.get(sup_doc_id) if sup_doc_id else None
        if sup_work_id == wid:
            sup_work_id = None

        record: Dict[str, Any] = {
            "id": wid,
            "type": saved_rec.get("type") or csl_type,
            "role": role,
            "title": title,
            "author": authors,
            "issued": issued,
            "publisher": saved_rec.get("publisher") or details.get("publisher") or details.get("organization") or paper.get("venue") or None,
            "number": saved_rec.get("number") or details.get("report_number") or extracted_nums.get(wid) or None,
            "version": saved_rec.get("version") or _extract_revision(canonical_doc.get("filename") or "") or None,
            "DOI": saved_rec.get("DOI") or paper.get("doi") or (doi_m.group(1) if doi_m else None),
            "OSTI": saved_rec.get("OSTI") or details.get("osti_id") or (osti_m.group(1) if osti_m else None),
            "URL": saved_rec.get("URL") or links.get(canonical_did) or None,
            "abstract": saved_rec.get("abstract") or paper.get("abstract") or None,
            "keyword": list(saved_rec.get("keyword") or details.get("keywords") or []),
            "license": saved_rec.get("license") or details.get("license") or None,
            "release_status": saved_rec.get("release_status") or "unlimited_public",
            "canonical_rendition_id": canonical_rend_id,
            "superseded_by": saved_rec.get("superseded_by") or sup_work_id,
            "custom": custom_fields,
            "schema_org_type": saved_rec.get("schema_org_type") or schema_org_type,
        }

        # Track suggested vs confirmed status for every populated field.
        field_status: Dict[str, str] = {}
        for k in ("title", "role", "number", "DOI", "OSTI", "URL", "publisher", "issued"):
            if saved_status.get(k):
                field_status[k] = saved_status[k]
            elif record.get(k):
                field_status[k] = "confirmed" if (k in saved_rec or (k == "role" and "role" in sw)) else "suggested"
            else:
                field_status[k] = "missing"
        for ck in sorted(custom_schema.keys()):
            fk = f"custom.{ck}"
            if saved_status.get(fk):
                field_status[fk] = saved_status[fk]
            elif _is_populated(custom_fields.get(ck)):
                field_status[fk] = "confirmed" if (ck in saved_custom or ck in doc_custom) else "suggested"
            else:
                field_status[fk] = "missing"
        record["field_status"] = field_status

        works.append(record)
        if prof.get("rendition_policy") == "all_grouped":
            renditions.extend(work_rends)
        else:
            renditions.extend([r for r in work_rends if r["is_canonical"]])

    return works, renditions, doc_to_work


def save_work_record(
    collection_id: str,
    work_id: str,
    *,
    role: str,
    record: Dict[str, Any],
    field_status: Optional[Dict[str, str]] = None,
    rendition_assignments: Optional[List[Dict[str, Any]]] = None,
    actor: str = "operator",
) -> Dict[str, Any]:
    """Curator API: persist confirmed bibliographic fields, role, and rendition links."""
    from services import audit

    wid = safe_work_id(work_id)
    if role not in ROLES:
        raise StaticExportError(f"role must be one of {', '.join(ROLES)}.", "option")
    path = _db_path(collection_id)
    if not path.exists():
        raise StaticExportError(f"Collection '{collection_id}' has no index database.", "not_found")
    now = _now()
    fstatus = dict(field_status or {k: "confirmed" for k, v in record.items() if v is not None})
    with sqlite_connect(path) as conn:
        _ensure(conn)
        conn.execute(
            """INSERT INTO static_works (work_id, role, record_json, field_status_json, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(work_id) DO UPDATE SET
                   role = excluded.role,
                   record_json = excluded.record_json,
                   field_status_json = excluded.field_status_json,
                   updated_at = excluded.updated_at""",
            (wid, role, json.dumps(record, sort_keys=True), json.dumps(fstatus, sort_keys=True), now),
        )
        for ra in rendition_assignments or []:
            did = str(ra["document_id"])
            rid = ra.get("rendition_id") or ("rend-" + hashlib.sha256(did.encode("utf-8")).hexdigest()[:10])
            conn.execute(
                """INSERT INTO static_work_renditions
                   (document_id, work_id, rendition_id, kind, revision, is_canonical, public_url)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(document_id) DO UPDATE SET
                       work_id = excluded.work_id,
                       rendition_id = excluded.rendition_id,
                       kind = excluded.kind,
                       revision = excluded.revision,
                       is_canonical = excluded.is_canonical,
                       public_url = excluded.public_url""",
                (
                    did, wid, rid,
                    str(ra.get("kind") or "native_pdf"),
                    ra.get("revision"),
                    1 if ra.get("is_canonical") else 0,
                    ra.get("public_url"),
                ),
            )
        conn.commit()
    audit.record("collection.static_work_saved", actor=actor, collection_id=collection_id,
                 detail={"work_id": wid, "role": role})
    return {"work_id": wid, "role": role, "record": record, "field_status": fstatus}


def check_profile_completeness(
    works: Sequence[Dict[str, Any]],
    profile: Dict[str, Any],
) -> Dict[str, Any]:
    """Check missing required fields, custom_schema compliance, and missing expected works."""
    role_policy = profile.get("role_policy") or DEFAULT_ROLE_POLICY
    required = list(profile.get("required_fields") or [])
    custom_schema = validate_custom_schema(profile.get("custom_schema") or {})
    published_works: List[Dict[str, Any]] = []
    published_ids = set()
    missing_fields: List[Dict[str, Any]] = []
    invalid_custom_values: List[Dict[str, Any]] = []

    for w in works:
        if role_policy.get(w["role"], "exclude") != "publish_full":
            continue
        published_works.append(w)
        published_ids.add(w["id"])
        w_custom = w.get("custom") or {}
        missing: List[str] = []
        for field in required:
            if field.startswith("custom."):
                ck = field.split(".", 1)[1]
                if not _is_populated(w_custom.get(ck)):
                    missing.append(field)
            elif not w.get(field):
                missing.append(field)
        for ck, spec in custom_schema.items():
            req_roles = spec.get("required_for") if isinstance(spec, dict) else None
            val = w_custom.get(ck)
            if req_roles and w["role"] in req_roles and not _is_populated(val):
                fk = f"custom.{ck}"
                if fk not in missing:
                    missing.append(fk)
            if _is_populated(val):
                ok, reason = validate_custom_value(val, spec)
                if not ok:
                    invalid_custom_values.append({
                        "work_id": w["id"],
                        "field": ck,
                        "value": val,
                        "reason": reason or "invalid value",
                    })
        if missing:
            missing_fields.append({"work_id": w["id"], "role": w["role"], "missing": sorted(missing)})

    total_pub = len(published_works)
    missing_custom_fields: Dict[str, Dict[str, Any]] = {}
    for ck in sorted(custom_schema.keys()):
        populated = sum(1 for w in published_works if _is_populated((w.get("custom") or {}).get(ck)))
        miss_count = total_pub - populated
        if miss_count > 0:
            missing_custom_fields[ck] = {
                "missing": miss_count,
                "populated": populated,
                "total": total_pub,
                "coverage": round(populated / total_pub, 4) if total_pub > 0 else 0.0,
            }

    invalid_custom_values.sort(key=lambda item: (item["work_id"], item["field"]))
    expected = [safe_work_id(x) for x in (profile.get("expected_works") or [])]
    missing_expected = sorted(wid for wid in expected if wid not in published_ids)
    return {
        "missing_required_fields": missing_fields,
        "missing_expected_works": missing_expected,
        "invalid_custom_values": invalid_custom_values,
        "missing_custom_fields": missing_custom_fields,
    }
