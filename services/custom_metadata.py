"""Custom key/value document metadata validation, normalization, and SQL filter builder.

Shared by MetadataStore, Search/Ask APIs, /api/v1, and MCP tools so custom
fields (area, plant_zone, partners, report_number, publication_date, etc.)
have one canonical validation and filtering rule everywhere in Clio.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple, Union

MAX_KEYS_PER_DOCUMENT = 64
MAX_VALUES_PER_KEY = 64
MAX_KEY_LENGTH = 64
MAX_VALUE_LENGTH = 500

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
_FILTER_OPS = frozenset({
    "eq", "neq", "in", "not_in", "all", "contains",
    "gte", "gt", "lte", "lt", "exists",
})
_RANGE_SQL = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<"}


def normalize_key(raw: Any) -> str:
    """Normalize a metadata key to lowercase snake/dot/hyphen identifier."""
    if not isinstance(raw, str):
        raise ValueError(f"Metadata key must be a string, got {type(raw).__name__}")
    key = re.sub(r"\s+", "_", raw.strip().lower())
    if not key or len(key) > MAX_KEY_LENGTH or not _KEY_RE.match(key):
        raise ValueError(
            f"Invalid metadata key {raw!r}: use 1-{MAX_KEY_LENGTH} letters, digits, '_', '-' or '.'"
        )
    return key


def _scalar_to_str(value: Any, key: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        cleaned = value.strip()
        if len(cleaned) > MAX_VALUE_LENGTH:
            raise ValueError(
                f"Metadata value for {key!r} exceeds {MAX_VALUE_LENGTH} characters"
            )
        return cleaned
    raise ValueError(
        f"Metadata value for {key!r} must be a string, number, boolean, or list of those"
    )


def normalize_metadata_payload(
    raw: Any, *, allow_none: bool = True
) -> Dict[str, Optional[Tuple[List[str], bool]]]:
    """Validate and normalize a document metadata dict for storage.

    Returns ``{norm_key: ([display_values], is_list) | None}``.
    A value of ``None`` means "clear this key" when merging.
    """
    if not isinstance(raw, dict):
        raise ValueError("Metadata must be a JSON object of key/value pairs")
    if len(raw) > MAX_KEYS_PER_DOCUMENT:
        raise ValueError(f"At most {MAX_KEYS_PER_DOCUMENT} metadata keys per document")

    out: Dict[str, Optional[Tuple[List[str], bool]]] = {}
    for raw_key, raw_val in raw.items():
        key = normalize_key(raw_key)
        if raw_val is None:
            if allow_none:
                out[key] = None
            continue
        if isinstance(raw_val, (list, tuple)):
            seen: set[str] = set()
            values: List[str] = []
            for item in raw_val:
                if item is None:
                    continue
                s = _scalar_to_str(item, key)
                if not s:
                    continue
                norm = s.lower()
                if norm not in seen:
                    seen.add(norm)
                    values.append(s)
            if len(values) > MAX_VALUES_PER_KEY:
                raise ValueError(
                    f"Metadata key {key!r} has too many values (max {MAX_VALUES_PER_KEY})"
                )
            if not values:
                if allow_none:
                    out[key] = None
            else:
                out[key] = (values, True)
        else:
            s = _scalar_to_str(raw_val, key)
            if not s:
                if allow_none:
                    out[key] = None
            else:
                out[key] = ([s], False)
    return out


def rows_to_metadata_dict(
    rows: List[Tuple[str, str, int]]
) -> Dict[str, Union[str, List[str]]]:
    """Reconstruct ``{key: value | [values]}`` from ``(key, value, is_list)`` rows."""
    grouped: Dict[str, Tuple[List[str], bool]] = {}
    for key, val, is_list in rows:
        entry = grouped.get(key)
        if entry is None:
            grouped[key] = ([val], bool(is_list))
        else:
            entry[0].append(val)
            if is_list:
                grouped[key] = (entry[0], True)
    result: Dict[str, Union[str, List[str]]] = {}
    for key, (vals, is_list) in grouped.items():
        if is_list or len(vals) > 1:
            result[key] = vals
        elif vals:
            result[key] = vals[0]
    return result


def normalize_metadata_filter(raw: Any) -> Optional[Dict[str, Dict[str, Any]]]:
    """Validate and normalize a ``filters.metadata`` dict.

    Accepted forms per key:
      - scalar (str/int/float/bool): case-insensitive exact match
      - list of scalars: match documents with ANY of those values
      - operator dict with keys from:
        eq, neq, in, not_in, all, contains, gte, gt, lte, lt, exists
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("filters.metadata must be an object mapping metadata keys to filter values")
    if not raw:
        return None

    normalized: Dict[str, Dict[str, Any]] = {}
    for raw_key, spec in raw.items():
        key = normalize_key(raw_key)
        if spec is None:
            continue
        if isinstance(spec, dict):
            if not spec:
                continue
            ops: Dict[str, Any] = {}
            for op, operand in spec.items():
                op_name = str(op).strip().lower()
                if op_name not in _FILTER_OPS:
                    raise ValueError(
                        f"Unknown metadata filter operator {op!r} for key {key!r}. "
                        f"Valid operators: {', '.join(sorted(_FILTER_OPS))}"
                    )
                if op_name == "exists":
                    if not isinstance(operand, bool):
                        raise ValueError(f"Operator 'exists' for {key!r} must be a boolean")
                    ops[op_name] = operand
                elif op_name in ("in", "not_in", "all"):
                    items = [operand] if not isinstance(operand, (list, tuple)) else list(operand)
                    cleaned = [_scalar_to_str(v, key) for v in items if v is not None]
                    cleaned = [v for v in cleaned if v]
                    if not cleaned:
                        raise ValueError(f"Operator {op_name!r} for {key!r} requires at least one value")
                    ops[op_name] = cleaned
                elif op_name in _RANGE_SQL:
                    if isinstance(operand, bool):
                        raise ValueError(f"Range operator {op_name!r} for {key!r} cannot use a boolean")
                    if isinstance(operand, (int, float)):
                        ops[op_name] = operand
                    else:
                        s = _scalar_to_str(operand, key)
                        if not s:
                            raise ValueError(f"Range operator {op_name!r} for {key!r} cannot be empty")
                        ops[op_name] = s
                else:  # eq, neq, contains
                    s = _scalar_to_str(operand, key)
                    if not s:
                        raise ValueError(f"Operator {op_name!r} for {key!r} cannot be empty")
                    ops[op_name] = s
            if ops:
                normalized[key] = ops
        elif isinstance(spec, (list, tuple)):
            cleaned = [_scalar_to_str(v, key) for v in spec if v is not None]
            cleaned = [v for v in cleaned if v]
            if cleaned:
                normalized[key] = {"in": cleaned}
        else:
            s = _scalar_to_str(spec, key)
            if s:
                normalized[key] = {"eq": s}

    return normalized or None


def build_metadata_filter_sql(
    metadata_filter: Dict[str, Any],
    doc_id_expr: str = "d.document_id",
) -> Tuple[List[str], List[Any]]:
    """Build parameterized SQL WHERE clauses for normalized metadata filters."""
    normalized = normalize_metadata_filter(metadata_filter)
    if not normalized:
        return [], []

    clauses: List[str] = []
    params: List[Any] = []

    for key, ops in normalized.items():
        for op, operand in ops.items():
            if op == "eq":
                clauses.append(
                    f"EXISTS (SELECT 1 FROM document_metadata dm "
                    f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND dm.value_norm = ?)"
                )
                params.extend([key, str(operand).lower()])
            elif op == "neq":
                clauses.append(
                    f"NOT EXISTS (SELECT 1 FROM document_metadata dm "
                    f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND dm.value_norm = ?)"
                )
                params.extend([key, str(operand).lower()])
            elif op == "in":
                vals = [str(v).lower() for v in operand]
                marks = ",".join("?" for _ in vals)
                clauses.append(
                    f"EXISTS (SELECT 1 FROM document_metadata dm "
                    f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND dm.value_norm IN ({marks}))"
                )
                params.append(key)
                params.extend(vals)
            elif op == "not_in":
                vals = [str(v).lower() for v in operand]
                marks = ",".join("?" for _ in vals)
                clauses.append(
                    f"NOT EXISTS (SELECT 1 FROM document_metadata dm "
                    f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND dm.value_norm IN ({marks}))"
                )
                params.append(key)
                params.extend(vals)
            elif op == "all":
                for val in operand:
                    clauses.append(
                        f"EXISTS (SELECT 1 FROM document_metadata dm "
                        f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND dm.value_norm = ?)"
                    )
                    params.extend([key, str(val).lower()])
            elif op == "contains":
                clauses.append(
                    f"EXISTS (SELECT 1 FROM document_metadata dm "
                    f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND INSTR(dm.value_norm, ?) > 0)"
                )
                params.extend([key, str(operand).lower()])
            elif op in _RANGE_SQL:
                sql_op = _RANGE_SQL[op]
                if isinstance(operand, (int, float)) and not isinstance(operand, bool):
                    clauses.append(
                        f"EXISTS (SELECT 1 FROM document_metadata dm "
                        f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? "
                        f"AND dm.value GLOB '*[0-9]*' AND CAST(dm.value AS REAL) {sql_op} ?)"
                    )
                    params.extend([key, float(operand)])
                else:
                    clauses.append(
                        f"EXISTS (SELECT 1 FROM document_metadata dm "
                        f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ? AND dm.value_norm {sql_op} ?)"
                    )
                    params.extend([key, str(operand).lower()])
            elif op == "exists":
                prefix = "EXISTS" if operand else "NOT EXISTS"
                clauses.append(
                    f"{prefix} (SELECT 1 FROM document_metadata dm "
                    f"WHERE dm.document_id = {doc_id_expr} AND dm.key = ?)"
                )
                params.append(key)

    return clauses, params


def parse_metadata_json(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """Parse a JSON string from a form field or query parameter into a metadata dict."""
    if raw is None or not isinstance(raw, (str, bytes, bytearray)) or not str(raw).strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid metadata JSON: {e}") from e
    if not isinstance(parsed, dict):
        raise ValueError("Metadata JSON must be an object of key/value pairs")
    return parsed


def canonical_filter_fingerprint(filters: Optional[Dict[str, Any]]) -> str:
    """Stable canonical string for cache fingerprinting of search/ask filters."""
    if not filters:
        return ""
    return json.dumps(filters, sort_keys=True, separators=(",", ":"), default=str)
