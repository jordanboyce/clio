"""Clean-room NRC Regulatory & Nuclear Engineering Adapter for Clio."""

from __future__ import annotations

from typing import List, Optional

from adapters.regulatory_nrc.tag_extractor import (
    extract_regulatory_and_equipment_tags,
    infer_regulatory_doc_type,
    infer_regulatory_section_path,
)
from services.adapters import BaseClioAdapter


class RegulatoryNrcAdapter(BaseClioAdapter):
    name = "regulatory_nrc"
    version = "1.0"

    def extract_tags(self, text: str) -> List[str]:
        return extract_regulatory_and_equipment_tags(text)

    def infer_section_path(self, text: str, current_path: Optional[str] = None) -> Optional[str]:
        return infer_regulatory_section_path(text, current_path)

    def infer_doc_type(self, filename: str, sample_text: str = "") -> Optional[str]:
        return infer_regulatory_doc_type(filename, sample_text)


def create_adapter() -> RegulatoryNrcAdapter:
    return RegulatoryNrcAdapter()
