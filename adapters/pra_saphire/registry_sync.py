"""Canonical PRA entity registry sync for ``adapters/pra_saphire``.

Synchronizes parsed ``PraModel`` objects (SAPHIRE MAR-D, Open-PSA MEF,
OpenPRA JSON) into:
  1. Clio Core's domain-agnostic ``entity_registry`` + ``entity_aliases``, and
  2. The adapter-owned ``pra_entities`` table inside the collection's
     ``metadata.db``.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.clock import utcnow
from services.pra import analysis
from services.pra.model import BasicEvent, PraModel
from services.sqlite_utils import sqlite_connect

logger = logging.getLogger(__name__)

# Common SAPHIRE basic-event failure-mode suffixes -> readable expansion for candidate search.
FAILURE_MODE_EXPANSIONS: Dict[str, str] = {
    "FS": "fail to start",
    "FTS": "fail to start",
    "FR": "fail to run",
    "FTR": "fail to run",
    "FO": "fail to open",
    "FTO": "fail to open",
    "FC": "fail to close",
    "FTC": "fail to close",
    "TM": "test and maintenance unavailability",
    "OOC": "out of service",
    "CCF": "common cause failure",
    "HE": "human error",
    "HEP": "human error probability",
    "PG": "plugged",
    "LF": "load failure",
    "LR": "fail to load and run",
    "SC": "spurious closure",
    "SO": "spurious operation",
}

_DIST_PATTERNS = (
    ("lognormal", re.compile(r"lognormal(?:\s+EF\s*=\s*([0-9.eE+-]+))?", re.IGNORECASE)),
    ("beta", re.compile(r"beta(?:\s+b\s*=\s*([0-9.eE+-]+))?", re.IGNORECASE)),
    ("gamma", re.compile(r"gamma(?:\s+alpha\s*=\s*([0-9.eE+-]+))?", re.IGNORECASE)),
    ("normal", re.compile(r"normal(?:\s+SD\s*=\s*([0-9.eE+-]+))?", re.IGNORECASE)),
    ("uniform", re.compile(r"uniform(?:\s+upper\s*=\s*([0-9.eE+-]+))?", re.IGNORECASE)),
)


def canonical_pra_entity_id(project_id: str, entity_type: str, native_id: str) -> str:
    """Stable canonical entity_id stored in both ``entity_registry`` and ``pra_entities``."""
    proj = re.sub(r"[^A-Za-z0-9._-]+", "-", (project_id or "model").strip())
    etype = (entity_type or "BasicEvent").strip()
    nid = (native_id or "").strip()
    return f"pra:{proj}:{etype}:{nid}"


def parse_event_tags(native_id: str, description: str = "") -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Heuristically extract ``(system_tag, component_tag, failure_mode)`` from a SAPHIRE ID.

    Examples:
      - ``AFW-MDP-A-FS`` -> ``('AFW', 'AFW-MDP-A', 'FS')``
      - ``EDG-1B-FR``    -> ``('EDG', 'EDG-1B', 'FR')``
      - ``MOV-101A-FO``  -> ``('MOV', 'MOV-101A', 'FO')``
    """
    raw = (native_id or "").strip().upper()
    parts = [p for p in re.split(r"[-_]", raw) if p]
    system_tag = parts[0] if parts and parts[0].isalpha() and 2 <= len(parts[0]) <= 6 else None
    failure_mode = None
    component_tag = None

    if len(parts) >= 2 and parts[-1] in FAILURE_MODE_EXPANSIONS:
        failure_mode = parts[-1]
        comp_parts = parts[:-1]
        if len(comp_parts) >= 2:
            component_tag = "-".join(comp_parts)
    elif len(parts) >= 2 and any(ch.isdigit() for ch in parts[1]):
        component_tag = f"{parts[0]}-{parts[1]}"

    # Also check description for explicit valve/component tags like MOV-101A or EDG-1B
    if not component_tag and description:
        m = re.search(
            r"\b(?:MOV|AOV|SOV|EDG|DG|AFW|HPI|LPI|CCW|SW|RCP|RHR|MDP|TDP)[-_][A-Z0-9]{1,6}(?:[-_][A-Z0-9]{1,4})?\b",
            description,
        )
        if m:
            component_tag = m.group(0)

    return system_tag, component_tag, failure_mode


def parse_distribution(uncertainty: Optional[str]) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Parse a verbatim uncertainty summary (e.g. 'beta b=2780', 'lognormal EF=3') into structured fields."""
    if not uncertainty or not str(uncertainty).strip():
        return None, None
    text = str(uncertainty).strip()
    for dist_name, pat in _DIST_PATTERNS:
        m = pat.search(text)
        if m:
            param_val = m.group(1)
            params: Dict[str, Any] = {}
            if param_val is not None:
                try:
                    num = float(param_val)
                except ValueError:
                    num = None
                key = {
                    "lognormal": "ef",
                    "beta": "beta",
                    "gamma": "alpha",
                    "normal": "sd",
                    "uniform": "upper",
                }[dist_name]
                if num is not None:
                    params[key] = num
            return dist_name, params or {"raw": text}
    return "point", {"raw": text}


def ensure_pra_entities_schema(conn: sqlite3.Connection) -> None:
    """Create the adapter-owned ``pra_entities`` table and indexes in ``metadata.db``."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pra_entities (
            entity_id           TEXT PRIMARY KEY,
            project_id          TEXT NOT NULL,
            source_document_id  TEXT NOT NULL,
            model_format        TEXT NOT NULL
                                CHECK (model_format IN ('saphire-mard', 'open-psa-mef', 'openpra-json')),
            entity_type         TEXT NOT NULL
                                CHECK (entity_type IN (
                                    'InitiatingEvent', 'EventTree', 'FaultTree', 'Gate',
                                    'BasicEvent', 'HouseEvent', 'CCFGroup', 'HumanErrorEvent',
                                    'Sequence', 'EndState', 'MinimalCutSet'
                                )),
            native_id           TEXT NOT NULL,
            display_name        TEXT NOT NULL DEFAULT '',
            description         TEXT NOT NULL DEFAULT '',
            system_tag          TEXT DEFAULT NULL,
            component_tag       TEXT DEFAULT NULL,
            failure_mode        TEXT DEFAULT NULL,
            calc_type           TEXT DEFAULT NULL,
            mean_probability    REAL DEFAULT NULL,
            failure_rate        REAL DEFAULT NULL,
            mission_time_hr     REAL DEFAULT NULL,
            distribution_type   TEXT DEFAULT NULL,
            distribution_params TEXT DEFAULT NULL,
            ccf_group_id        TEXT DEFAULT NULL,
            hep_method          TEXT DEFAULT NULL,
            importance_json     TEXT DEFAULT NULL,
            attributes_json     TEXT NOT NULL DEFAULT '{}',
            updated_at          TEXT NOT NULL,
            UNIQUE (project_id, source_document_id, entity_type, native_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_pra_entities_project_type
        ON pra_entities(project_id, entity_type, native_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_pra_entities_tags
        ON pra_entities(system_tag, component_tag)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_pra_entities_source_doc
        ON pra_entities(source_document_id)
    """)


def delete_pra_entities_for_documents(conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
    """Remove ``pra_entities`` (and their ``entity_registry``/``entity_aliases`` rows) for deleted models."""
    if not document_ids:
        return
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "pra_entities" not in tables:
        return
    for i in range(0, len(document_ids), 900):
        batch = list(document_ids[i:i + 900])
        marks = ",".join("?" for _ in batch)
        eids = [
            r[0]
            for r in conn.execute(
                f"SELECT entity_id FROM pra_entities WHERE source_document_id IN ({marks})",
                batch,
            ).fetchall()
        ]
        conn.execute(f"DELETE FROM pra_entities WHERE source_document_id IN ({marks})", batch)
        if eids:
            for j in range(0, len(eids), 900):
                eb = eids[j:j + 900]
                emarks = ",".join("?" for _ in eb)
                if "entity_evidence_links" in tables:
                    conn.execute(f"DELETE FROM entity_evidence_links WHERE entity_id IN ({emarks})", eb)
                if "entity_aliases" in tables:
                    conn.execute(f"DELETE FROM entity_aliases WHERE entity_id IN ({emarks})", eb)
                if "entity_registry" in tables:
                    conn.execute(f"DELETE FROM entity_registry WHERE entity_id IN ({emarks})", eb)


def _compute_importance_snapshot(model: PraModel) -> Dict[str, Dict[str, Any]]:
    """Compute screening importance metrics per basic event from the model's highest-priority cut set list."""
    if not model.cut_sets:
        return {}
    # Prefer end_state (e.g. CD), then fault_tree, then sequence.
    rank_order = {"end_state": 0, "fault_tree": 1, "sequence": 2}
    chosen = sorted(model.cut_sets, key=lambda c: (rank_order.get(c.kind, 9), -len(c.cut_sets)))[0]
    if not chosen.cut_sets:
        return {}
    try:
        basis = analysis.BASIS_RARE_EVENT if chosen.kind == "sequence" else None
        result = analysis.importance(model, chosen.cut_sets, basis=basis)
        out: Dict[str, Dict[str, Any]] = {}
        for row in result.rows:
            out[row.event] = {
                "context": chosen.context,
                "kind": chosen.kind,
                "basis": result.basis,
                "fv": row.fussell_vesely,
                "raw": row.raw,
                "rrw": row.rrw,
                "birnbaum": row.birnbaum,
                "cut_sets": row.cut_sets,
            }
        return out
    except Exception as exc:  # noqa: BLE001 - screening snapshot must never fail ingest
        logger.debug("Skipping importance snapshot for %s: %s", model.name, exc)
        return {}


def sync_pra_model_entities(
    db_path: Path,
    document_id: str,
    model: PraModel,
) -> Dict[str, int]:
    """Upsert all entities of ``model`` into ``entity_registry`` and ``pra_entities``."""
    project_id = (model.name or document_id).strip()
    fmt = model.source_format if model.source_format in ("saphire-mard", "open-psa-mef", "openpra-json") else "saphire-mard"
    now = utcnow().isoformat()
    imp_map = _compute_importance_snapshot(model)

    pra_rows: List[Tuple[Any, ...]] = []
    reg_rows: List[Tuple[Any, ...]] = []
    alias_rows: List[Tuple[Any, ...]] = []

    def _add(
        entity_type: str,
        native_id: str,
        *,
        description: str = "",
        calc_type: Optional[str] = None,
        mean_probability: Optional[float] = None,
        failure_rate: Optional[float] = None,
        mission_time_hr: Optional[float] = None,
        uncertainty: Optional[str] = None,
        attributes: Optional[Dict[str, Any]] = None,
    ) -> None:
        eid = canonical_pra_entity_id(project_id, entity_type, native_id)
        parsed_sys, parsed_comp, parsed_fm = parse_event_tags(native_id, description)
        attrs = dict(attributes or {})
        sys_tag = str(attrs.get("system_tag") or "").strip() or parsed_sys
        comp_tag = str(attrs.get("component_tag") or "").strip() or parsed_comp
        fm = str(attrs.get("failure_mode") or "").strip() or parsed_fm
        dist_type, dist_params = parse_distribution(uncertainty)
        ccf_group = attrs.get("ccf_group_id") or attrs.get("ccf_group") or (
            native_id if (calc_type or "").upper() == "R" else None
        )
        hep_method = attrs.get("hep_method") or ("SPAR-H" if (calc_type or "").upper() == "X" else None)
        imp = imp_map.get(native_id)

        pra_rows.append((
            eid,
            project_id,
            document_id,
            fmt,
            entity_type,
            native_id,
            native_id,
            description or "",
            sys_tag,
            comp_tag,
            fm,
            calc_type,
            mean_probability,
            failure_rate,
            mission_time_hr,
            dist_type,
            json.dumps(dist_params, sort_keys=True) if dist_params else None,
            ccf_group,
            hep_method,
            json.dumps(imp, sort_keys=True) if imp else None,
            json.dumps(attrs, sort_keys=True),
            now,
        ))
        reg_meta = {
            "project_id": project_id,
            "source_document_id": document_id,
            "native_id": native_id,
            "system_tag": sys_tag,
            "component_tag": comp_tag,
        }
        reg_rows.append((eid, native_id, f"pra:{entity_type.lower()}", json.dumps(reg_meta, sort_keys=True)))
        alias_rows.append((native_id.lower(), native_id, eid))
        if comp_tag and comp_tag.lower() != native_id.lower():
            alias_rows.append((f"{project_id.lower()}:{comp_tag.lower()}:{native_id.lower()}", comp_tag, eid))

    for name, be in model.initiating_events.items():
        _add(
            "InitiatingEvent", name,
            description=be.description,
            calc_type=be.calc_type,
            mean_probability=be.probability,
            failure_rate=be.failure_rate,
            mission_time_hr=be.mission_time,
            uncertainty=be.uncertainty,
            attributes=be.attributes,
        )

    for name, be in model.basic_events.items():
        if be.attributes.get("is_ccf_group"):
            etype = "CCFGroup"
        elif (be.calc_type or "").upper() == "X" or be.attributes.get("hep_method"):
            etype = "HumanErrorEvent"
        else:
            etype = "BasicEvent"
        _add(
            etype, name,
            description=be.description,
            calc_type=be.calc_type,
            mean_probability=be.probability,
            failure_rate=be.failure_rate,
            mission_time_hr=be.mission_time,
            uncertainty=be.uncertainty,
            attributes=be.attributes,
        )

    for name, he in model.house_events.items():
        _add(
            "HouseEvent", name,
            description=he.description,
            calc_type="TRUE" if he.state else "FALSE",
            mean_probability=1.0 if he.state else 0.0,
        )

    for name, ft in model.fault_trees.items():
        _add(
            "FaultTree", name,
            description=ft.description,
            attributes={"top": ft.top, "gate_count": len(ft.gates)},
        )

    for name, gate in model.gates.items():
        _add(
            "Gate", name,
            description=gate.description,
            attributes={"gate_type": gate.type, "k": gate.k, "tree": gate.tree, "inputs": gate.inputs},
        )

    for name, et in model.event_trees.items():
        _add(
            "EventTree", name,
            description=et.description,
            attributes={
                "initiating_event": et.initiating_event,
                "functional_events": et.functional_events,
                "sequence_count": len(et.sequences),
            },
        )
        for seq in et.sequences:
            _add(
                "Sequence", f"{name}/{seq.name}",
                description=seq.description,
                mean_probability=seq.frequency,
                attributes={
                    "event_tree": name,
                    "sequence_name": seq.name,
                    "end_state": seq.end_state,
                    "transfer": seq.transfer,
                    "logic": seq.logic,
                },
            )

    for name, desc in model.end_states.items():
        _add("EndState", name, description=desc)

    with sqlite_connect(db_path) as conn:
        ensure_pra_entities_schema(conn)
        # Preserve existing entity_evidence_links across re-indexes of the same document:
        # upsert rows rather than deleting all links.
        conn.executemany(
            """
            INSERT INTO entity_registry (entity_id, canonical_name, entity_type, metadata)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(entity_id) DO UPDATE SET
                canonical_name = excluded.canonical_name,
                entity_type = excluded.entity_type,
                metadata = excluded.metadata
            """,
            reg_rows,
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO entity_aliases (alias_norm, alias, entity_id)
            VALUES (?, ?, ?)
            """,
            alias_rows,
        )
        conn.executemany(
            """
            INSERT INTO pra_entities (
                entity_id, project_id, source_document_id, model_format, entity_type,
                native_id, display_name, description, system_tag, component_tag,
                failure_mode, calc_type, mean_probability, failure_rate, mission_time_hr,
                distribution_type, distribution_params, ccf_group_id, hep_method,
                importance_json, attributes_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_id) DO UPDATE SET
                project_id = excluded.project_id,
                source_document_id = excluded.source_document_id,
                model_format = excluded.model_format,
                entity_type = excluded.entity_type,
                native_id = excluded.native_id,
                display_name = excluded.display_name,
                description = excluded.description,
                system_tag = excluded.system_tag,
                component_tag = excluded.component_tag,
                failure_mode = excluded.failure_mode,
                calc_type = excluded.calc_type,
                mean_probability = excluded.mean_probability,
                failure_rate = excluded.failure_rate,
                mission_time_hr = excluded.mission_time_hr,
                distribution_type = excluded.distribution_type,
                distribution_params = excluded.distribution_params,
                ccf_group_id = excluded.ccf_group_id,
                hep_method = excluded.hep_method,
                importance_json = excluded.importance_json,
                attributes_json = excluded.attributes_json,
                updated_at = excluded.updated_at
            """,
            pra_rows,
        )
        conn.commit()

    return {
        "total": len(pra_rows),
        "basic_events": len(model.basic_events),
        "initiating_events": len(model.initiating_events),
        "fault_trees": len(model.fault_trees),
        "event_trees": len(model.event_trees),
    }


def _hydrate_pra_entity(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["distribution_params"] = json.loads(d["distribution_params"]) if d.get("distribution_params") else None
    d["importance"] = json.loads(d.pop("importance_json")) if d.get("importance_json") else None
    d["attributes"] = json.loads(d.pop("attributes_json") or "{}")
    return d


def list_pra_projects(db_path: Path) -> List[Dict[str, Any]]:
    with sqlite_connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        ensure_pra_entities_schema(conn)
        rows = conn.execute(
            """
            SELECT pe.project_id,
                   pe.source_document_id,
                   pe.model_format,
                   d.filename,
                   COUNT(*) AS entity_count,
                   SUM(CASE WHEN pe.entity_type IN ('BasicEvent', 'HumanErrorEvent', 'InitiatingEvent') THEN 1 ELSE 0 END) AS event_count,
                   SUM(CASE WHEN pe.entity_type = 'FaultTree' THEN 1 ELSE 0 END) AS fault_tree_count,
                   SUM(CASE WHEN EXISTS (
                       SELECT 1 FROM entity_evidence_links l
                       WHERE l.entity_id = pe.entity_id AND l.lifecycle_state = 'SUPERSEDED_BY_DOC_UPDATE'
                   ) THEN 1 ELSE 0 END) AS stale_entity_count,
                   SUM(CASE WHEN EXISTS (
                       SELECT 1 FROM entity_evidence_links l
                       WHERE l.entity_id = pe.entity_id AND l.lifecycle_state = 'ENGINEER_VERIFIED'
                   ) THEN 1 ELSE 0 END) AS verified_entity_count
            FROM pra_entities pe
            LEFT JOIN documents d ON d.document_id = pe.source_document_id
            GROUP BY pe.project_id, pe.source_document_id, pe.model_format, d.filename
            ORDER BY pe.project_id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def get_pra_entity(
    db_path: Path,
    *,
    project_id: str,
    native_id: str,
    entity_type: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    with sqlite_connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        ensure_pra_entities_schema(conn)
        if entity_type:
            row = conn.execute(
                """
                SELECT * FROM pra_entities
                WHERE LOWER(project_id) = LOWER(?) AND LOWER(entity_type) = LOWER(?) AND LOWER(native_id) = LOWER(?)
                LIMIT 1
                """,
                (project_id, entity_type, native_id),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM pra_entities
                WHERE LOWER(project_id) = LOWER(?) AND LOWER(native_id) = LOWER(?)
                ORDER BY CASE entity_type
                    WHEN 'BasicEvent' THEN 0
                    WHEN 'HumanErrorEvent' THEN 1
                    WHEN 'InitiatingEvent' THEN 2
                    WHEN 'FaultTree' THEN 3
                    ELSE 4
                END
                LIMIT 1
                """,
                (project_id, native_id),
            ).fetchone()
        return _hydrate_pra_entity(row) if row else None


def list_pra_entities(
    db_path: Path,
    *,
    project_id: str,
    entity_types: Optional[Sequence[str]] = None,
    status_filter: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 500,
) -> List[Dict[str, Any]]:
    """List PRA entities for the workbench tree with basis status counts & filtering."""
    clauses = ["LOWER(pe.project_id) = LOWER(?)"]
    params: List[Any] = [project_id]
    if entity_types:
        marks = ",".join("?" for _ in entity_types)
        clauses.append(f"pe.entity_type IN ({marks})")
        params.extend(entity_types)
    if query and query.strip():
        like = f"%{query.strip().lower()}%"
        clauses.append("(LOWER(pe.native_id) LIKE ? OR LOWER(pe.description) LIKE ? OR LOWER(COALESCE(pe.component_tag,'')) LIKE ?)")
        params.extend([like, like, like])

    where_sql = " AND ".join(clauses)
    with sqlite_connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        ensure_pra_entities_schema(conn)
        rows = conn.execute(
            f"""
            SELECT pe.*,
                   (SELECT COUNT(*) FROM entity_evidence_links l WHERE l.entity_id = pe.entity_id AND l.lifecycle_state = 'ENGINEER_VERIFIED') AS verified_count,
                   (SELECT COUNT(*) FROM entity_evidence_links l WHERE l.entity_id = pe.entity_id AND l.lifecycle_state = 'UNDER_REVIEW') AS under_review_count,
                   (SELECT COUNT(*) FROM entity_evidence_links l WHERE l.entity_id = pe.entity_id AND l.lifecycle_state = 'DRAFT_AI_PROPOSED') AS candidate_count,
                   (SELECT COUNT(*) FROM entity_evidence_links l WHERE l.entity_id = pe.entity_id AND l.lifecycle_state = 'SUPERSEDED_BY_DOC_UPDATE') AS stale_count
            FROM pra_entities pe
            WHERE {where_sql}
            ORDER BY pe.entity_type ASC, pe.native_id ASC
            LIMIT ?
            """,
            [*params, max(1, min(int(limit), 2000))],
        ).fetchall()

    out: List[Dict[str, Any]] = []
    for row in rows:
        item = _hydrate_pra_entity(row)
        vc = int(item.get("verified_count") or 0)
        uc = int(item.get("under_review_count") or 0)
        cc = int(item.get("candidate_count") or 0)
        sc = int(item.get("stale_count") or 0)
        if sc > 0:
            basis_status = "STALE_BASIS_WARNING"
        elif vc > 0:
            basis_status = "VERIFIED"
        elif uc > 0:
            basis_status = "UNDER_REVIEW"
        elif cc > 0:
            basis_status = "CANDIDATE_ONLY"
        else:
            basis_status = "MISSING_BASIS"
        item["basis_status"] = basis_status

        if status_filter:
            sf = status_filter.strip().lower()
            if sf == "missing" and basis_status not in ("MISSING_BASIS", "CANDIDATE_ONLY"):
                continue
            if sf == "stale" and basis_status != "STALE_BASIS_WARNING":
                continue
            if sf == "verified" and basis_status != "VERIFIED":
                continue
            if sf == "under_review" and basis_status != "UNDER_REVIEW":
                continue
        out.append(item)
    return out
