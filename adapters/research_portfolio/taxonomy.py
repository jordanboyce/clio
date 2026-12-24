"""Configuration-driven taxonomy loader & validator for ``adapters/research_portfolio``.

Keeps all R&D pathway vocabularies (pillars, plant functions, horizons,
personas, and capability problem catalogs) strictly data-driven rather than
hardcoded into Clio Core or SQL DDL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_PRESETS_DIR = Path(__file__).resolve().parent / "presets"

DEFAULT_PRESET_NAME = "lwrs_plant_optimization"

VALID_MILESTONE_STATUSES = ("PLANNED", "IN_PROGRESS", "PILOTED", "PUBLISHED")
VALID_EDGE_TYPES = (
    "FEEDS_INTO",
    "PREREQUISITE_FOR",
    "PILOTS",
    "SUPERSEDES",
    "EXTENDS",
    "ENABLES_HORIZON",
)
VALID_METRIC_CATEGORIES = (
    "OM_COST_REDUCTION",
    "LABOR_HOURS_SAVED",
    "RISK_REDUCTION",
    "REGULATORY_IMPACT",
    "OUTAGE_REDUCTION",
    "ROI_PAYBACK",
    "RELIABILITY_GAIN",
    "OTHER",
)


def load_preset_taxonomy(preset_name: str = DEFAULT_PRESET_NAME) -> Dict[str, Any]:
    """Load a bundled taxonomy preset JSON by name (e.g. ``lwrs_plant_optimization``)."""
    safe_name = Path(str(preset_name or DEFAULT_PRESET_NAME)).stem
    path = _PRESETS_DIR / f"{safe_name}.json"
    if not path.is_file():
        available = sorted(p.stem for p in _PRESETS_DIR.glob("*.json"))
        raise ValueError(
            f"Unknown research portfolio taxonomy preset '{preset_name}'. "
            f"Available: {', '.join(available)}"
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    return validate_taxonomy(data)


def load_taxonomy_file(path: Path) -> Dict[str, Any]:
    """Load and validate a custom taxonomy JSON file from disk."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return validate_taxonomy(raw)


def _extract_ids(items: Sequence[Any]) -> List[str]:
    out: List[str] = []
    for item in items or ():
        if isinstance(item, dict):
            val = str(item.get("id") or item.get("label") or "").strip()
        else:
            val = str(item or "").strip()
        if val and val not in out:
            out.append(val)
    return out


def validate_taxonomy(config: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and normalize a portfolio taxonomy configuration dictionary."""
    if not isinstance(config, dict):
        raise ValueError("Taxonomy configuration must be a JSON object")

    taxonomy_id = str(config.get("taxonomy_id") or "").strip()
    if not taxonomy_id:
        raise ValueError("Taxonomy configuration requires a non-empty 'taxonomy_id'")

    pillars = config.get("research_pillars") or []
    functions = config.get("plant_functions") or []
    horizons = config.get("transformation_horizons") or []
    personas = config.get("personas") or []

    if not _extract_ids(pillars):
        raise ValueError("Taxonomy requires at least one entry in 'research_pillars'")
    if not _extract_ids(functions):
        raise ValueError("Taxonomy requires at least one entry in 'plant_functions'")
    if not _extract_ids(horizons):
        raise ValueError("Taxonomy requires at least one entry in 'transformation_horizons'")

    statuses = _extract_ids(config.get("milestone_statuses") or list(VALID_MILESTONE_STATUSES))
    normalized = {
        "taxonomy_id": taxonomy_id,
        "name": str(config.get("name") or taxonomy_id).strip(),
        "version": str(config.get("version") or "1.0.0").strip(),
        "description": str(config.get("description") or "").strip(),
        "research_pillars": [
            (
                {"id": str(p["id"]).strip(), "label": str(p.get("label") or p["id"]).strip(),
                 "description": str(p.get("description") or "").strip()}
                if isinstance(p, dict)
                else {"id": str(p).strip(), "label": str(p).strip(), "description": ""}
            )
            for p in pillars
            if (isinstance(p, dict) and str(p.get("id") or "").strip()) or (not isinstance(p, dict) and str(p or "").strip())
        ],
        "plant_functions": _extract_ids(functions),
        "transformation_horizons": [
            (
                {
                    "id": str(h["id"]).strip(),
                    "label": str(h.get("label") or h["id"]).strip(),
                    "target_year": h.get("target_year"),
                }
                if isinstance(h, dict)
                else {"id": str(h).strip(), "label": str(h).strip(), "target_year": None}
            )
            for h in horizons
            if (isinstance(h, dict) and str(h.get("id") or "").strip()) or (not isinstance(h, dict) and str(h or "").strip())
        ],
        "milestone_statuses": statuses or list(VALID_MILESTONE_STATUSES),
        "personas": [
            {
                "id": str(p["id"]).strip(),
                "label": str(p.get("label") or p["id"]).strip(),
                "short_label": str(p.get("short_label") or p.get("label") or p["id"]).strip(),
                "focus_keywords": [str(k).strip().lower() for k in (p.get("focus_keywords") or []) if str(k).strip()],
            }
            for p in personas
            if isinstance(p, dict) and str(p.get("id") or "").strip()
        ] or [
            {"id": "UTILITY_EXECUTIVE", "label": "Utility Executive / Business Case", "short_label": "Executive ROI", "focus_keywords": []},
            {"id": "PLANT_ENGINEER", "label": "Plant / PRA / I&C Engineer", "short_label": "Plant Engineer", "focus_keywords": []},
            {"id": "REGULATORY_REVIEWER", "label": "Licensing & Regulatory Reviewer", "short_label": "Regulatory / Licensing", "focus_keywords": []},
        ],
        "capability_problems": list(config.get("capability_problems") or []),
    }
    return normalized


def allowed_pillars(taxonomy: Dict[str, Any]) -> List[str]:
    return _extract_ids(taxonomy.get("research_pillars") or [])


def allowed_functions(taxonomy: Dict[str, Any]) -> List[str]:
    return _extract_ids(taxonomy.get("plant_functions") or [])


def allowed_horizons(taxonomy: Dict[str, Any]) -> List[str]:
    return _extract_ids(taxonomy.get("transformation_horizons") or [])


def allowed_personas(taxonomy: Dict[str, Any]) -> List[str]:
    return _extract_ids(taxonomy.get("personas") or [])


def validate_milestone_against_taxonomy(
    milestone: Dict[str, Any],
    taxonomy: Optional[Dict[str, Any]],
) -> None:
    """Validate pillar, plant_function, horizon, status, and TRL against active taxonomy."""
    trl = milestone.get("trl_level")
    if trl is not None:
        if isinstance(trl, bool) or not isinstance(trl, int) or not (1 <= trl <= 9):
            raise ValueError("trl_level must be an integer between 1 and 9")

    status = str(milestone.get("status") or "PLANNED").strip().upper()
    valid_statuses = set(
        (taxonomy or {}).get("milestone_statuses") or VALID_MILESTONE_STATUSES
    )
    if status not in valid_statuses:
        raise ValueError(f"status '{status}' must be one of: {', '.join(sorted(valid_statuses))}")

    if not taxonomy:
        return

    pillar = milestone.get("research_pillar")
    pillars = allowed_pillars(taxonomy)
    if pillar and pillars and pillar not in pillars:
        raise ValueError(
            f"research_pillar '{pillar}' is not defined in taxonomy '{taxonomy['taxonomy_id']}'. "
            f"Allowed: {', '.join(pillars)}"
        )

    fn = milestone.get("plant_function")
    functions = allowed_functions(taxonomy)
    if fn and functions and fn not in functions:
        raise ValueError(
            f"plant_function '{fn}' is not defined in taxonomy '{taxonomy['taxonomy_id']}'. "
            f"Allowed: {', '.join(functions)}"
        )

    horizon = milestone.get("transformation_horizon")
    horizons = allowed_horizons(taxonomy)
    if horizon and horizons and horizon not in horizons:
        raise ValueError(
            f"transformation_horizon '{horizon}' is not defined in taxonomy '{taxonomy['taxonomy_id']}'. "
            f"Allowed: {', '.join(horizons)}"
        )
