"""Clean-room read-only SQLite PRA project reader for SAPHIRE 9 (and SQLite-backed PRA tools).

Design principles:
1. **Clean-room & schema-adaptive:** SAPHIRE 9 transitions project storage from
   legacy MAR-D / DBF files to SQLite project databases. Rather than hardcoding
   proprietary internal table names, this reader introspects standard PRA/SAPHIRE
   table and column aliases (and accepts an optional JSON ``schema_mapping``
   override via ``CLIO_SAPHIRE9_SCHEMA_MAP``) to normalize entities into Clio's
   canonical ``PraModel``.
2. **Strictly read-only:** Opens SQLite files with ``mode=ro`` + ``PRAGMA query_only = ON``
   so Clio can safely read a SAPHIRE 9 project file without locking or mutating it.
3. **8 -> 9 Upgrade-Safe Entity Lineage:** Normalizes ``project_id`` and
   ``native_id`` identically to the SAPHIRE 8 MAR-D reader so canonical IDs
   (``pra:{project_id}:{entity_type}:{native_id}``) remain invariant across a
   SAPHIRE 8 MAR-D -> SAPHIRE 9 SQLite upgrade—preserving all existing NQA-1
   verified ``entity_evidence_links`` and hash-chained ``audit_verifications``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from pathlib import Path, PurePath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from services.pra.model import (
    GATE_TYPES,
    BasicEvent,
    CutSetList,
    EventTree,
    FaultTree,
    Gate,
    PraModel,
    Sequence as PraSequence,
)
from services.pra.readers.base import PraFormatError, Source, check_size

SOURCE_FORMAT = "saphire9-sqlite"
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_EXTENSIONS = frozenset({".saph", ".saphire", ".sqlite", ".sqlite3", ".db"})

# Tables characteristic of Clio's own internal SQLite DBs — never sniff as PRA projects.
_CLIO_INTERNAL_TABLES = frozenset({
    "citation_spans",
    "document_revisions",
    "entity_evidence_links",
    "audit_verifications",
    "chunks",
    "documents",
    "collections",
})

# Default clean-room table alias sets (case-insensitive matching).
DEFAULT_TABLE_ALIASES: Dict[str, Tuple[str, ...]] = {
    "project": ("projects", "project", "project_info", "saphire_project", "model_metadata"),
    "basic_events": ("basic_events", "basicevents", "basic_event", "basicevent", "be_info", "bei"),
    "fault_trees": ("fault_trees", "faulttrees", "fault_tree", "faulttree", "ft_info", "ftd"),
    "gates": ("gates", "ft_gates", "fault_tree_gates", "gate_logic", "ftl_gates"),
    "gate_inputs": ("gate_inputs", "ft_gate_inputs", "gate_children", "fault_tree_inputs"),
    "event_trees": ("event_trees", "eventtrees", "event_tree", "eventtree", "et_info", "etd"),
    "sequences": ("sequences", "et_sequences", "event_tree_sequences", "end_states", "endstates"),
    "cut_sets": ("cut_sets", "cutsets", "minimal_cut_sets", "ft_cutsets", "csd"),
}


def _load_schema_mapping(override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if override:
        return override
    env_path = os.environ.get("CLIO_SAPHIRE9_SCHEMA_MAP", "").strip()
    if env_path and Path(env_path).is_file():
        try:
            return json.loads(Path(env_path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def _open_readonly_path(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _table_names(conn: sqlite3.Connection) -> Dict[str, str]:
    """Return mapping of lowercase_table_name -> actual_table_name."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(r[0]).lower(): str(r[0]) for r in rows}


def _resolve_table(
    tables: Dict[str, str],
    role: str,
    mapping: Dict[str, Any],
) -> Optional[str]:
    explicit = (mapping.get("tables") or {}).get(role)
    if explicit and str(explicit).lower() in tables:
        return tables[str(explicit).lower()]
    for alias in DEFAULT_TABLE_ALIASES.get(role, ()):
        if alias.lower() in tables:
            return tables[alias.lower()]
    return None


def _col_val(row: sqlite3.Row, candidates: Sequence[str], default: Any = None) -> Any:
    keys = {k.lower(): k for k in row.keys()}
    for c in candidates:
        actual = keys.get(c.lower())
        if actual is not None:
            val = row[actual]
            if val is not None and val != "":
                return val
    return default


def _float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _looks_like_pra_sqlite_conn(conn: sqlite3.Connection, mapping: Optional[Dict[str, Any]] = None) -> bool:
    tables = _table_names(conn)
    if not tables:
        return False
    # Never misidentify Clio's own databases or generic non-PRA SQLite files.
    if len(_CLIO_INTERNAL_TABLES.intersection(tables.keys())) >= 2:
        return False
    cfg = _load_schema_mapping(mapping)
    has_be = _resolve_table(tables, "basic_events", cfg) is not None
    has_ft = _resolve_table(tables, "fault_trees", cfg) is not None
    has_et = _resolve_table(tables, "event_trees", cfg) is not None
    return has_be or has_ft or has_et


def looks_like_saphire9_sqlite_path(path: Path, mapping: Optional[Dict[str, Any]] = None) -> bool:
    """Fast header check + read-only SQLite table sniff on a file path."""
    try:
        with open(path, "rb") as fh:
            if fh.read(len(SQLITE_MAGIC)) != SQLITE_MAGIC:
                return False
        with _open_readonly_path(path) as conn:
            return _looks_like_pra_sqlite_conn(conn, mapping=mapping)
    except (OSError, sqlite3.Error):
        return False


def looks_like_saphire9_sqlite_bytes(data: bytes, mapping: Optional[Dict[str, Any]] = None) -> bool:
    """Sniff SQLite PRA project bytes safely without mutating anything on disk."""
    if not data or not data.startswith(SQLITE_MAGIC):
        return False
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(prefix="clio_s9_sniff_", suffix=".sqlite", delete=False) as tf:
            tf.write(data)
            tmp_path = Path(tf.name)
        with _open_readonly_path(tmp_path) as conn:
            return _looks_like_pra_sqlite_conn(conn, mapping=mapping)
    except (OSError, sqlite3.Error):
        return False
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _read_conn_to_model(
    conn: sqlite3.Connection,
    *,
    filename: str,
    schema_mapping: Optional[Dict[str, Any]] = None,
) -> PraModel:
    tables = _table_names(conn)
    cfg = _load_schema_mapping(schema_mapping)
    if not _looks_like_pra_sqlite_conn(conn, mapping=cfg):
        raise PraFormatError(
            f"{filename} is a SQLite database but does not contain recognizable SAPHIRE 9 / PRA tables."
        )

    # 1. Project metadata (preserve SAPHIRE 8 project name for 8 -> 9 upgrade continuity)
    project_name = PurePath(filename).stem
    project_desc = ""
    proj_tbl = _resolve_table(tables, "project", cfg)
    if proj_tbl:
        row = conn.execute(f'SELECT * FROM "{proj_tbl}" LIMIT 1').fetchone()
        if row:
            project_name = str(
                _col_val(row, ("project_id", "project_name", "name", "code", "title"), project_name)
            ).strip()
            project_desc = str(_col_val(row, ("description", "desc", "notes", "summary"), "")).strip()

    model = PraModel(
        name=project_name,
        source_format=SOURCE_FORMAT,
        source_files=[PurePath(filename).name],
        description=project_desc,
    )

    # 2. Basic Events (and Initiating Events flagged via is_initiating / event_class)
    be_tbl = _resolve_table(tables, "basic_events", cfg)
    if be_tbl:
        for row in conn.execute(f'SELECT * FROM "{be_tbl}"').fetchall():
            name = str(_col_val(row, ("name", "native_id", "event_id", "be_name", "id"), "")).strip()
            if not name:
                continue
            desc = str(_col_val(row, ("description", "desc", "title"), "")).strip()
            prob = _float_or_none(_col_val(row, ("calc_prob", "mean_probability", "probability", "prob", "value")))
            lam = _float_or_none(_col_val(row, ("failure_rate", "lambda", "rate")))
            mission = _float_or_none(_col_val(row, ("mission_time_hr", "mission_time", "mission")))
            calc_type = _col_val(row, ("calc_type", "fdt", "failure_data_type"))
            dist = _col_val(row, ("distribution", "distribution_type", "uncertainty", "udt"))
            dist_val = _col_val(row, ("dist_param", "ud_value", "error_factor", "beta"))
            uncertainty = f"{dist} {dist_val}".strip() if dist and dist_val is not None else (str(dist) if dist else None)

            attrs: Dict[str, Any] = {}
            for attr_key, col_names in (
                ("system_tag", ("system_tag", "system", "sys_code")),
                ("component_tag", ("component_tag", "component", "comp_id", "tag")),
                ("failure_mode", ("failure_mode", "fmode", "mode")),
                ("ccf_group_id", ("ccf_group_id", "ccf_group", "ccf_name")),
                ("hep_method", ("hep_method", "hra_method")),
            ):
                val = _col_val(row, col_names)
                if val is not None:
                    attrs[attr_key] = str(val).strip()

            ev = BasicEvent(
                name=name,
                description=desc,
                probability=prob,
                failure_rate=lam,
                mission_time=mission,
                calc_type=str(calc_type).strip() if calc_type is not None else None,
                uncertainty=uncertainty,
                attributes=attrs,
            )
            is_init = str(_col_val(row, ("is_initiating", "initiating", "init", "event_class"), "")).strip().lower()
            if is_init in ("1", "true", "y", "yes", "ie", "initiating", "initiating_event"):
                model.initiating_events[name] = ev
            else:
                model.basic_events[name] = ev

    # 3. Fault Trees & Gates
    ft_tbl = _resolve_table(tables, "fault_trees", cfg)
    ft_top_by_name: Dict[str, str] = {}
    if ft_tbl:
        for row in conn.execute(f'SELECT * FROM "{ft_tbl}"').fetchall():
            ft_name = str(_col_val(row, ("name", "native_id", "ft_name", "id"), "")).strip()
            if not ft_name:
                continue
            top_gate = str(_col_val(row, ("top_gate", "top_event", "root_gate"), ft_name)).strip()
            ft_desc = str(_col_val(row, ("description", "desc", "title"), "")).strip()
            ft_top_by_name[ft_name] = top_gate
            model.fault_trees[ft_name] = FaultTree(
                name=ft_name,
                top=top_gate,
                description=ft_desc,
                gates=[],
            )

    # Optional child-inputs table keyed by gate name/id
    inputs_by_gate: Dict[str, List[str]] = {}
    gi_tbl = _resolve_table(tables, "gate_inputs", cfg)
    if gi_tbl:
        for row in conn.execute(f'SELECT * FROM "{gi_tbl}"').fetchall():
            gname = str(_col_val(row, ("gate_name", "parent_gate", "gate_id"), "")).strip()
            child = str(_col_val(row, ("input_name", "child_name", "event_name", "member"), "")).strip()
            if gname and child:
                inputs_by_gate.setdefault(gname, []).append(child)

    gates_tbl = _resolve_table(tables, "gates", cfg)
    if gates_tbl:
        for row in conn.execute(f'SELECT * FROM "{gates_tbl}"').fetchall():
            gname = str(_col_val(row, ("name", "gate_name", "id"), "")).strip()
            if not gname:
                continue
            gtype_raw = str(_col_val(row, ("gate_type", "type", "operator", "op"), "or")).strip().lower()
            gtype = gtype_raw if gtype_raw in GATE_TYPES else "or"
            ft_name = str(_col_val(row, ("fault_tree", "ft_name", "tree_name"), "")).strip()
            raw_inputs = _col_val(row, ("inputs", "children", "members"))
            children: List[str] = list(inputs_by_gate.get(gname, []))
            if not children and isinstance(raw_inputs, str):
                if raw_inputs.strip().startswith("["):
                    try:
                        parsed = json.loads(raw_inputs)
                        if isinstance(parsed, list):
                            children = [str(x).strip() for x in parsed if str(x).strip()]
                    except json.JSONDecodeError:
                        pass
                if not children:
                    children = [p.strip() for p in raw_inputs.replace(",", " ").split() if p.strip()]
            gdesc = str(_col_val(row, ("description", "desc"), "")).strip()
            k_val = _col_val(row, ("k", "min_number", "vote_k"))
            model.gates[gname] = Gate(
                name=gname,
                type=gtype,
                inputs=children,
                k=int(k_val) if k_val is not None and str(k_val).isdigit() else None,
                tree=ft_name or None,
                description=gdesc,
            )
            if ft_name:
                if ft_name not in model.fault_trees:
                    model.fault_trees[ft_name] = FaultTree(name=ft_name, top=ft_name, gates=[])
                if gname not in model.fault_trees[ft_name].gates:
                    model.fault_trees[ft_name].gates.append(gname)

    # 4. Event Trees & Sequences
    et_tbl = _resolve_table(tables, "event_trees", cfg)
    if et_tbl:
        for row in conn.execute(f'SELECT * FROM "{et_tbl}"').fetchall():
            et_name = str(_col_val(row, ("name", "et_name", "native_id", "id"), "")).strip()
            if not et_name:
                continue
            ie = str(_col_val(row, ("initiating_event", "ie_name", "initiator"), "")).strip() or None
            et_desc = str(_col_val(row, ("description", "desc"), "")).strip()
            model.event_trees[et_name] = EventTree(
                name=et_name,
                initiating_event=ie,
                description=et_desc,
                functional_events=[],
                sequences=[],
            )

    seq_tbl = _resolve_table(tables, "sequences", cfg)
    if seq_tbl:
        for row in conn.execute(f'SELECT * FROM "{seq_tbl}"').fetchall():
            sname = str(_col_val(row, ("name", "sequence_name", "seq_name", "id"), "")).strip()
            if not sname:
                continue
            et_name = str(_col_val(row, ("event_tree", "et_name"), "")).strip()
            end_state = str(_col_val(row, ("end_state", "endstate", "consequence"), "")).strip() or None
            sdesc = str(_col_val(row, ("description", "desc"), "")).strip()
            seq = PraSequence(name=sname, end_state=end_state, description=sdesc)
            if et_name and et_name in model.event_trees:
                model.event_trees[et_name].sequences.append(seq)

    # 5. Cut Sets
    cs_tbl = _resolve_table(tables, "cut_sets", cfg)
    if cs_tbl:
        by_target: Dict[str, List[List[str]]] = {}
        for row in conn.execute(f'SELECT * FROM "{cs_tbl}"').fetchall():
            target = str(_col_val(row, ("target", "fault_tree", "ft_name", "sequence"), project_name)).strip()
            raw_events = _col_val(row, ("events", "cut_set", "members", "basic_events"))
            if not raw_events:
                continue
            if isinstance(raw_events, str) and raw_events.strip().startswith("["):
                try:
                    ev_list = [str(x).strip() for x in json.loads(raw_events) if str(x).strip()]
                except json.JSONDecodeError:
                    ev_list = []
            else:
                ev_list = [p.strip() for p in str(raw_events).replace("*", ",").split(",") if p.strip()]
            if ev_list:
                by_target.setdefault(target, []).append(ev_list)
        for target, sets in by_target.items():
            model.cut_sets.append(CutSetList(context=target, kind="fault_tree", cut_sets=sets))

    return model


def read_saphire9_sqlite(
    sources: List[Source],
    *,
    schema_mapping: Optional[Dict[str, Any]] = None,
) -> PraModel:
    """Read a SAPHIRE 9 / SQLite PRA project file from in-memory ``Source`` bytes."""
    if not sources:
        raise PraFormatError("No SQLite PRA files were given.")
    check_size(sources)
    filename, data = sources[0]
    if not data.startswith(SQLITE_MAGIC):
        raise PraFormatError(f"{filename} is not a SQLite database file.")
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(prefix="clio_s9_read_", suffix=".sqlite", delete=False) as tf:
            tf.write(data)
            tmp_path = Path(tf.name)
        with _open_readonly_path(tmp_path) as conn:
            return _read_conn_to_model(conn, filename=filename, schema_mapping=schema_mapping)
    except sqlite3.Error as exc:
        raise PraFormatError(f"{filename} could not be read as a SAPHIRE 9 SQLite project: {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
