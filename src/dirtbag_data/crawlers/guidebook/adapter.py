"""Guidebook adapter — procesa documentos locales (PDF, JSON, Markdown, CSV).

Fase 5: prioriza documentos propios, aportados por usuarios o autorizados.
No hace scraping; solo ingestión de archivos estructurados.

Ejemplos de fuentes:
- PDFs de guías escaneados (con OCR previo)
- JSON exportado de apps de escalada (Vertical-Life, 8a.nu export)
- CSVs de recopilaciones comunitarias
- Markdown/YAML de topos colaborativos
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from dirtbag_data.config import Settings
from dirtbag_data.pipeline.change_detection import content_hash
from dirtbag_data.storage.observations import ObservationInput
from dirtbag_data.storage.raw import LocalRawStorage


@dataclass
class GuidebookSource:
    """Describe un documento origen."""
    source_id: str           # ej: "pitumarca-guidebook-2024"
    source_type: str         # "pdf", "json", "csv", "markdown", "yaml"
    file_path: Path
    metadata: dict[str, Any]  # autor, fecha, versión, licencia, etc.


@dataclass
class ParsedGuidebookRoute:
    """Ruta extraída de un documento guía (sin HTML)."""
    source_entity_id: str    # ID único dentro del documento
    source_name: str         # nombre de la ruta
    source_grade: str        # grado tal como aparece
    grade_system: str        # "french", "yds", "font", "v_scale", "uiaa"
    length_raw: str | None = None
    length_m: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    discipline: str | None = None
    pitches: list[dict] | None = None
    area_path: list[str] | None = None  # jerarquía: zona > sector > ...
    description: str | None = None
    extra: dict[str, Any] | None = None  # campos adicionales


class BaseGuidebookParser(ABC):
    """Parser base para un formato de documento."""

    @abstractmethod
    def parse(self, file_path: Path) -> list[ParsedGuidebookRoute]:
        """Extrae rutas del documento."""
        ...

    def validate_route(self, route: ParsedGuidebookRoute) -> bool:
        """Validación básica: nombre + grado requeridos."""
        return bool(route.source_name and route.source_grade)


class GuidebookIngestor:
    """Ingiere documentos guía → RAW storage + source_observations."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.storage = LocalRawStorage(settings.storage.raw_path)

    def ingest(
        self,
        source: GuidebookSource,
        parser: BaseGuidebookParser,
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Procesa un documento completo."""
        from dirtbag_data.storage.db import create_db_engine
        from dirtbag_data.storage.observations import (
            ensure_source,
            record_crawl_run,
            record_observation,
        )

        # 1. Guardar RAW (copia del documento original)
        raw_key = self.storage.save_file(source.source_type, source.file_path)

        # 2. Parsear rutas
        routes = parser.parse(source.file_path)
        valid_routes = [r for r in routes if parser.validate_route(r)]

        # 3. Escribir observaciones
        written = 0
        unchanged = 0
        errors = 0
        started_at = datetime.now()

        engine = None
        if not dry_run:
            engine = create_db_engine(self.settings.database.url)
            conn_cm = engine.begin()
        else:
            from contextlib import nullcontext
            conn_cm = nullcontext()

        with conn_cm as conn:
            source_db_id = None
            if conn is not None:
                source_db_id = ensure_source(
                    conn,
                    name=source.source_id,
                    base_url=f"file://{source.file_path}",
                    type_="guidebook",
                )

            for route in valid_routes:
                try:
                    obs = ObservationInput(
                        source_entity_id=route.source_entity_id,
                        source_url=f"file://{source.file_path}#{route.source_entity_id}",
                        source_name=route.source_name,
                        source_grade=route.source_grade,
                        source_length=route.length_raw,
                        source_status="active",
                        source_coordinates=(
                            (route.latitude, route.longitude)
                            if route.latitude is not None and route.longitude is not None
                            else None
                        ),
                        normalized_data={
                            "name": route.source_name,
                            "grade_value": route.source_grade,
                            "grade_system": route.grade_system,
                            "length_raw": route.length_raw,
                            "length_m": route.length_m,
                            "latitude": route.latitude,
                            "longitude": route.longitude,
                            "discipline": route.discipline,
                            "pitches": route.pitches,
                            "area_path": route.area_path,
                            "description": route.description,
                            "extra": route.extra,
                        },
                        content_hash=content_hash(
                            name=route.source_name,
                            grade_value=route.source_grade,
                            grade_system=route.grade_system,
                            length_m=route.length_m,
                            latitude=route.latitude,
                            longitude=route.longitude,
                            status="active",
                        ),
                        raw_object_key=raw_key,
                        observed_at=started_at,
                    )
                    if conn is not None and source_db_id is not None:
                        if record_observation(conn, source_db_id, obs):
                            written += 1
                        else:
                            unchanged += 1
                except Exception as exc:
                    errors += 1
                    print(f"Error processing route {route.source_entity_id}: {exc}")

            if conn is not None and source_db_id is not None:
                record_crawl_run(
                    conn,
                    source_id=source_db_id,
                    scope=source.source_id,
                    started_at=started_at,
                    finished_at=datetime.now(),
                    status="completed" if errors == 0 else "partial",
                    pages_processed=1,
                    routes_found=len(valid_routes),
                    routes_changed=unchanged,
                    routes_new=written,
                    errors=errors,
                    logs=f"Guidebook: {source.file_path.name}",
                )

        return {
            "source": source.source_id,
            "file": str(source.file_path),
            "routes_parsed": len(routes),
            "routes_valid": len(valid_routes),
            "written": written,
            "unchanged": unchanged,
            "errors": errors,
            "raw_key": raw_key,
        }


# Ejemplo de parser para JSON (formato Pitumarca)
class JsonGuidebookParser(BaseGuidebookParser):
    """Parser para JSON con estructura conocida."""

    def parse(self, file_path: Path) -> list[ParsedGuidebookRoute]:
        import json
        data = json.loads(file_path.read_text(encoding="utf-8"))
        routes = []

        # Espera estructura: {"routes": [...], "metadata": {...}}
        for item in data.get("routes", []):
            routes.append(ParsedGuidebookRoute(
                source_entity_id=str(item.get("id", item.get("name", ""))),
                source_name=item["name"],
                source_grade=item["grade"],
                grade_system=item.get("grade_system", "french"),
                length_raw=item.get("length"),
                length_m=item.get("length_m"),
                latitude=item.get("lat"),
                longitude=item.get("lng"),
                discipline=item.get("discipline"),
                pitches=item.get("pitches"),
                area_path=item.get("area_path", []),
                description=item.get("description"),
                extra={k: v for k, v in item.items()
                       if k not in ["id", "name", "grade", "grade_system", "length",
                                    "length_m", "lat", "lng", "discipline", "pitches",
                                    "area_path", "description"]},
            ))
        return routes


class PitumarcaGuidebookParser(BaseGuidebookParser):
    """Parser específico para el formato Pitumarca (Perú).

    Estructura:
    - grade_french / grade_yds
    - height_m (longitud)
    - coordinates {lat, lng}
    - sector_id, sector
    """

    def parse(self, file_path: Path) -> list[ParsedGuidebookRoute]:
        import json
        data = json.loads(file_path.read_text(encoding="utf-8"))
        routes = []

        for item in data.get("routes", []):
            # Determinar sistema de grado preferido
            if "grade_french" in item:
                grade = item["grade_french"]
                grade_sys = "french"
            elif "grade_yds" in item:
                grade = item["grade_yds"]
                grade_sys = "yds"
            else:
                grade = item.get("grade", "?")
                grade_sys = "french"

            routes.append(ParsedGuidebookRoute(
                source_entity_id=item["id"],
                source_name=item["name"],
                source_grade=grade,
                grade_system=grade_sys,
                length_raw=str(item.get("height_m", "")) + "m" if item.get("height_m") else None,
                length_m=item.get("height_m"),
                latitude=item.get("coordinates", {}).get("lat"),
                longitude=item.get("coordinates", {}).get("lng"),
                discipline=item.get("discipline"),
                pitches=None,
                area_path=[item.get("zone", ""), item.get("sector", "")],
                description=item.get("source"),
                extra={
                    "country": item.get("country"),
                    "state": item.get("state"),
                    "zone": item.get("zone"),
                    "sector_id": item.get("sector_id"),
                    "year": item.get("year"),
                    "first_ascent": item.get("first_ascent"),
                    "status": item.get("status"),
                    "grade_french": item.get("grade_french"),
                    "grade_yds": item.get("grade_yds"),
                },
            ))
        return routes