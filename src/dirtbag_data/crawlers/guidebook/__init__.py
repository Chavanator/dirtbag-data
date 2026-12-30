"""Guidebook adapter package (Phase 5: local document ingestion)."""

from dirtbag_data.crawlers.guidebook.adapter import (
    BaseGuidebookParser,
    GuidebookIngestor,
    GuidebookSource,
    JsonGuidebookParser,
    ParsedGuidebookRoute,
    PitumarcaGuidebookParser,
)

__all__ = [
    "BaseGuidebookParser",
    "GuidebookIngestor",
    "GuidebookSource",
    "JsonGuidebookParser",
    "ParsedGuidebookRoute",
    "PitumarcaGuidebookParser",
]