"""OpenPRA / SAPHIRE JSON exchange reader and serializer (``openpra-exchange.v1``).

Sniffs JSON files strictly by content so ordinary JSON files (configs, logs,
package manifests) continue indexing as regular JSON documents, while
OpenPRA / SAPHIRE JSON model exports normalize into Clio's canonical
``PraModel`` and synchronize into ``pra_entities``.
"""

from __future__ import annotations

import json
from pathlib import PurePath
from typing import Any, Dict, List, Optional

from services.pra.model import (
    GATE_TYPES,
    BasicEvent,
    CutSetList,
    EventTree,
    FaultTree,
    Gate,
    HouseEvent,
    PraModel,
    Sequence,
    SequencePathStep,
)
from services.pra.readers.base import PraFormatError, Source, check_size, decode

SOURCE_FORMAT = "openpra-json"
SCHEMA_VERSION_ID = "openpra-exchange.v1"


def looks_like_openpra_json(head_or_text: str | bytes) -> bool:
    """Fast content sniff for OpenPRA / SAPHIRE JSON exchange payloads."""
    text = decode(head_or_text) if isinstance(head_or_text, (bytes, bytearray)) else str(head_or_text or "")
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return False
    # Exact schema marker (works even on truncated _HEAD_BYTES)
    if '"openpra-exchange.v1"' in stripped or '"openpra-json"' in stripped:
        return True
    # Also accept OpenPRA-style JSON with top-level fault_trees + basic_events
    if '"fault_trees"' in stripped and '"basic_events"' in stripped and (
        '"entities"' in stripped or '"initiating_events"' in stripped or '"event_trees"' in stripped
    ):
        return True
    return False


def _format_uncertainty(dist: Any) -> Optional[str]:
    if not isinstance(dist, dict):
        return str(dist) if dist else None
    dtype = str(dist.get("type") or "").strip()
    params = dist.get("params") if isinstance(dist.get("params"), dict) else {}
    if not dtype:
        return None
    if params:
        parts = [f"{k}={v}" for k, v in sorted(params.items())]
        return f"{dtype} {' '.join(parts)}"
    return dtype


def _float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _parse_event(item: Dict[str, Any]) -> BasicEvent:
    nid = str(item.get("native_id") or item.get("name") or item.get("id") or "").strip()
    if not nid:
        raise PraFormatError("OpenPRA JSON event entry is missing 'native_id'.")
    attrs = dict(item.get("attributes") or {})
    for key in ("system_tag", "component_tag", "failure_mode", "ccf_group_id", "hep_method"):
        if item.get(key):
            attrs[key] = item[key]
    if item.get("entity_type") == "HumanErrorEvent" and not attrs.get("hep_method"):
        attrs["hep_method"] = "HRA"
    calc_type = item.get("calc_type")
    if item.get("entity_type") == "HumanErrorEvent" and not calc_type:
        calc_type = "X"
    return BasicEvent(
        name=nid,
        description=str(item.get("description") or ""),
        probability=_float_or_none(item.get("mean_probability", item.get("probability"))),
        failure_rate=_float_or_none(item.get("failure_rate_per_hr", item.get("failure_rate"))),
        mission_time=_float_or_none(item.get("mission_time_hr", item.get("mission_time"))),
        calc_type=str(calc_type) if calc_type is not None else None,
        uncertainty=_format_uncertainty(item.get("distribution") or item.get("uncertainty")),
        attributes=attrs,
    )


def read_openpra_json(sources: List[Source]) -> PraModel:
    """Read one or more OpenPRA JSON files into a single ``PraModel``."""
    if not sources:
        raise PraFormatError("No OpenPRA JSON files were given.")
    check_size(sources)

    model: Optional[PraModel] = None
    source_files: List[str] = []
    ccf_groups_meta: List[Dict[str, Any]] = []

    for filename, raw in sources:
        source_files.append(PurePath(filename).name)
        try:
            payload = json.loads(decode(raw))
        except json.JSONDecodeError as exc:
            raise PraFormatError(f"{filename} is not valid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise PraFormatError(f"{filename} must contain a JSON object.")

        entities = payload.get("entities") if isinstance(payload.get("entities"), dict) else payload
        proj_name = str(
            payload.get("project_id")
            or payload.get("model_name")
            or payload.get("name")
            or PurePath(filename).stem
        ).strip()
        if model is None:
            model = PraModel(
                name=proj_name,
                source_format=SOURCE_FORMAT,
                source_files=[],
                description=str(payload.get("description") or ""),
            )

        for ie in entities.get("initiating_events") or []:
            if isinstance(ie, dict):
                ev = _parse_event(ie)
                model.initiating_events[ev.name] = ev

        for be in entities.get("basic_events") or []:
            if isinstance(be, dict):
                ev = _parse_event(be)
                model.basic_events[ev.name] = ev

        for he in entities.get("house_events") or []:
            if isinstance(he, dict):
                nid = str(he.get("native_id") or he.get("name") or "").strip()
                if nid:
                    model.house_events[nid] = HouseEvent(
                        name=nid,
                        state=bool(he.get("state", True)),
                        description=str(he.get("description") or ""),
                    )

        for ft in entities.get("fault_trees") or []:
            if not isinstance(ft, dict):
                continue
            ft_name = str(ft.get("native_id") or ft.get("name") or "").strip()
            if not ft_name:
                continue
            gate_names: List[str] = []
            for g in ft.get("gates") or []:
                if not isinstance(g, dict):
                    continue
                gname = str(g.get("native_id") or g.get("name") or "").strip()
                if not gname:
                    continue
                gtype = str(g.get("gate_type") or g.get("type") or "or").strip().lower()
                if gtype not in GATE_TYPES:
                    gtype = "other"
                inputs = [str(x).strip() for x in (g.get("inputs") or []) if str(x).strip()]
                k_val = int(g["k"]) if g.get("k") is not None else None
                model.gates[gname] = Gate(
                    name=gname,
                    type=gtype,
                    inputs=inputs,
                    k=k_val,
                    tree=ft_name,
                    description=str(g.get("description") or ""),
                )
                gate_names.append(gname)
            top = str(ft.get("top_gate") or ft.get("top") or (gate_names[0] if gate_names else "")).strip() or None
            model.fault_trees[ft_name] = FaultTree(
                name=ft_name,
                top=top,
                description=str(ft.get("description") or ""),
                gates=gate_names,
            )

        for et in entities.get("event_trees") or []:
            if not isinstance(et, dict):
                continue
            et_name = str(et.get("native_id") or et.get("name") or "").strip()
            if not et_name:
                continue
            seqs: List[Sequence] = []
            for s in et.get("sequences") or []:
                if not isinstance(s, dict):
                    continue
                sname = str(s.get("native_id") or s.get("name") or "").strip()
                if not sname:
                    continue
                steps = [
                    SequencePathStep(
                        functional_event=str(p.get("functional_event") or p.get("top") or ""),
                        state=str(p.get("state") or "failure"),
                    )
                    for p in (s.get("path") or [])
                    if isinstance(p, dict)
                ]
                seqs.append(
                    Sequence(
                        name=sname,
                        end_state=s.get("end_state"),
                        path=steps,
                        logic=[str(x) for x in (s.get("logic") or [])],
                        frequency=_float_or_none(s.get("frequency")),
                        description=str(s.get("description") or ""),
                        transfer=s.get("transfer"),
                    )
                )
            model.event_trees[et_name] = EventTree(
                name=et_name,
                initiating_event=et.get("initiating_event"),
                description=str(et.get("description") or ""),
                functional_events=[str(x) for x in (et.get("functional_events") or [])],
                sequences=seqs,
            )

        raw_end_states = entities.get("end_states")
        if isinstance(raw_end_states, dict):
            for es_name, es_desc in raw_end_states.items():
                model.end_states[str(es_name)] = str(es_desc or "")
        elif isinstance(raw_end_states, list):
            for es in raw_end_states:
                if isinstance(es, dict) and es.get("native_id"):
                    model.end_states[str(es["native_id"])] = str(es.get("description") or "")

        for grp in entities.get("ccf_groups") or []:
            if not isinstance(grp, dict):
                continue
            gid = str(grp.get("native_id") or grp.get("name") or "").strip()
            if not gid:
                continue
            members = [str(m).strip() for m in (grp.get("member_events") or []) if str(m).strip()]
            g_meta = {
                "native_id": gid,
                "model_type": str(grp.get("model_type") or "alpha_factor"),
                "parameters": dict(grp.get("parameters") or {}),
                "member_events": members,
                "description": str(grp.get("description") or ""),
            }
            ccf_groups_meta.append(g_meta)
            for member in members:
                if member in model.basic_events:
                    model.basic_events[member].attributes["ccf_group_id"] = gid
                    model.basic_events[member].attributes["ccf_model"] = g_meta["model_type"]

        # Group flat minimal_cut_sets rows by (context, kind, event_tree)
        grouped_mcs: Dict[tuple, List[List[str]]] = {}
        for mcs in entities.get("minimal_cut_sets") or []:
            if not isinstance(mcs, dict):
                continue
            ctx = str(mcs.get("context") or "").strip()
            events = [str(e).strip() for e in (mcs.get("events") or []) if str(e).strip()]
            if not ctx or not events:
                continue
            kind = str(mcs.get("kind") or "fault_tree").strip()
            if kind not in ("fault_tree", "sequence", "end_state"):
                kind = "fault_tree"
            et_ref = mcs.get("event_tree")
            grouped_mcs.setdefault((ctx, kind, et_ref), []).append(events)

        for (ctx, kind, et_ref), cs_rows in grouped_mcs.items():
            model.cut_sets.append(
                CutSetList(
                    context=ctx,
                    kind=kind,
                    cut_sets=cs_rows,
                    source="model",
                    event_tree=et_ref,
                )
            )

    assert model is not None
    model.source_files = source_files
    # Store CCF groups cleanly on a reserved model attribute or first member so registry_sync emits CCFGroup rows
    if ccf_groups_meta:
        for grp in ccf_groups_meta:
            gid = grp["native_id"]
            if gid not in model.basic_events:
                model.basic_events[gid] = BasicEvent(
                    name=gid,
                    description=grp["description"] or f"CCF Group ({grp['model_type']})",
                    calc_type="R",
                    attributes={"is_ccf_group": True, **grp},
                )
            else:
                model.basic_events[gid].attributes["ccf_group_meta"] = grp
    return model


def export_openpra_json(model: PraModel, *, project_id: Optional[str] = None) -> Dict[str, Any]:
    """Serialize any ``PraModel`` into canonical ``openpra-exchange.v1`` JSON."""
    pid = (project_id or model.name or "pra-model").strip()
    return {
        "schema_version": SCHEMA_VERSION_ID,
        "project_id": pid,
        "model_name": model.name,
        "description": model.description,
        "source_format": model.source_format
        if model.source_format in ("saphire-mard", "open-psa-mef", "openpra-json")
        else SOURCE_FORMAT,
        "entities": {
            "initiating_events": [
                {
                    "native_id": be.name,
                    "entity_type": "InitiatingEvent",
                    "description": be.description,
                    "mean_probability": be.probability,
                    "failure_rate_per_hr": be.failure_rate,
                    "mission_time_hr": be.mission_time,
                    "calc_type": be.calc_type,
                    "attributes": be.attributes,
                }
                for be in model.initiating_events.values()
            ],
            "basic_events": [
                {
                    "native_id": be.name,
                    "entity_type": "HumanErrorEvent" if (be.calc_type or "").upper() == "X" else "BasicEvent",
                    "description": be.description,
                    "mean_probability": be.probability,
                    "failure_rate_per_hr": be.failure_rate,
                    "mission_time_hr": be.mission_time,
                    "calc_type": be.calc_type,
                    "attributes": be.attributes,
                }
                for be in model.basic_events.values()
            ],
            "house_events": [
                {"native_id": he.name, "state": he.state, "description": he.description}
                for he in model.house_events.values()
            ],
            "fault_trees": [
                {
                    "native_id": ft.name,
                    "description": ft.description,
                    "top_gate": ft.top,
                    "gates": [
                        {
                            "native_id": g.name,
                            "gate_type": g.type,
                            "k": g.k,
                            "inputs": g.inputs,
                            "description": g.description,
                        }
                        for gname in ft.gates
                        if (g := model.gates.get(gname)) is not None
                    ],
                }
                for ft in model.fault_trees.values()
            ],
            "event_trees": [
                {
                    "native_id": et.name,
                    "description": et.description,
                    "initiating_event": et.initiating_event,
                    "functional_events": et.functional_events,
                    "sequences": [
                        {
                            "native_id": s.name,
                            "end_state": s.end_state,
                            "transfer": s.transfer,
                            "frequency": s.frequency,
                            "description": s.description,
                            "logic": s.logic,
                            "path": [{"functional_event": p.functional_event, "state": p.state} for p in s.path],
                        }
                        for s in et.sequences
                    ],
                }
                for et in model.event_trees.values()
            ],
            "end_states": dict(model.end_states),
            "minimal_cut_sets": [
                {
                    "context": c.context,
                    "kind": c.kind,
                    "event_tree": c.event_tree,
                    "rank": rank,
                    "events": cs,
                }
                for c in model.cut_sets
                for rank, cs in enumerate(c.cut_sets, start=1)
            ],
        },
    }
