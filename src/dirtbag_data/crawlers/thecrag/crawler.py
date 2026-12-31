"""Crawler de The Crag — recorrido BFS del árbol de áreas (spec §24-§26).

Estrategia de descubrimiento (ver docs/sources/thecrag.md): las vistas de
listado completo requieren login; sin sesión solo hay (a) las rutas destacadas
en cada página de área y (b) el grafo de sub-áreas. Se recorre el árbol de
áreas y, de cada página, se toman sus filas de ruta y sus hijos.

Flujo por página: fetch → RAW (append-only) → parse → hash → observación.
Errores por página no abortan el crawl (NFR-001): se cuentan y se continúa.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from dirtbag_data.config.loader import Settings
from dirtbag_data.crawlers.http import PoliteClient, PoliteHttpError
from dirtbag_data.crawlers.thecrag.parser import (
    parse_area_page,
    parse_route_page,
    parse_topodata_links,
)
from dirtbag_data.models.records import ParsedRoute, RouteLink
from dirtbag_data.pipeline.change_detection import content_hash
from dirtbag_data.storage.db import create_db_engine
from dirtbag_data.storage.observations import (
    ObservationInput,
    ensure_source,
    record_crawl_run,
    record_observation,
)
from dirtbag_data.storage.raw import LocalRawStorage

logger = logging.getLogger(__name__)

SOURCE_NAME = "thecrag"


@dataclass
class CrawlSummary:
    scope: str
    areas: int = 0
    route_links: int = 0
    route_pages: int = 0
    written: int | None = None  # None en dry-run
    unchanged: int = 0
    errors: int = 0
    error_messages: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "areas": self.areas,
            "route_links": self.route_links,
            "route_pages": self.route_pages,
            "written": self.written,
            "unchanged": self.unchanged,
            "errors": self.errors,
        }


def _within_scope(seed_url: str, candidate_url: str) -> bool:
    """Evita seguir rutas de otras zonas enlazadas desde los topos."""
    seed_path = urlparse(seed_url).path.rstrip("/")
    candidate_path = urlparse(candidate_url).path
    return not seed_path or candidate_path.startswith(seed_path + "/")


def _observation_from(route: ParsedRoute, raw_key: str, observed_at: datetime) -> ObservationInput:
    grade = route.grade_value
    return ObservationInput(
        source_entity_id=route.source_entity_id,
        source_url=route.source_url,
        source_name=route.name,
        source_grade=route.grade_value,
        source_length=route.length_raw,
        source_status=route.status,
        source_coordinates=(
            (route.latitude, route.longitude)
            if route.latitude is not None and route.longitude is not None
            else None
        ),
        normalized_data=route.model_dump(),
        content_hash=content_hash(
            name=route.name,
            grade_value=grade,
            grade_system=route.grade_system.value if route.grade_system else None,
            length_m=route.length_m,
            latitude=route.latitude,
            longitude=route.longitude,
            status=route.status,
        ),
        raw_object_key=raw_key,
        observed_at=observed_at,
    )


async def crawl_area_tree(
    settings: Settings,
    seed_url: str,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
    rate_limit_seconds: float | None = None,
) -> CrawlSummary:
    """BFS por el árbol de áreas; para cuando ``limit`` rutas candidatas están
    recolectadas y luego baja sus fichas hasta escribir ``limit`` observaciones."""
    summary = CrawlSummary(scope=seed_url)
    storage = LocalRawStorage(settings.storage.raw_path)
    client = PoliteClient.from_settings(
        settings.http,
        transport=transport,
    )
    if rate_limit_seconds is not None:
        client.rate_limit_seconds = rate_limit_seconds

    engine = None
    source_id: str | None = None
    started_at = datetime.now(UTC)
    try:
        if not dry_run:
            engine = create_db_engine(settings.database.url)
            source_cfg = settings.crawlers.sources.get(SOURCE_NAME)
            base_url = source_cfg.base_url if source_cfg else "https://www.thecrag.com"
            # Transacción corta: el crawl HTTP puede tardar minutos y el pooler
            # de Supabase no debe mantener una transacción abierta mientras tanto.
            with engine.begin() as conn:
                source_id = ensure_source(conn, name=SOURCE_NAME, base_url=base_url)

        # --- fase 1: BFS del árbol de áreas ---
        area_queue: deque[str] = deque([seed_url])
        visited_areas: set[str] = set()
        route_links: dict[str, RouteLink] = {}
        while area_queue:
            area_url = area_queue.popleft()
            if area_url in visited_areas:
                continue
            visited_areas.add(area_url)
            try:
                html = await client.get_text(area_url)
            except PoliteHttpError as exc:
                summary.errors += 1
                summary.error_messages.append(str(exc))
                logger.warning("area failed: %s", exc)
                continue
            storage.save(SOURCE_NAME, area_url, html)
            try:
                page = parse_area_page(html, area_url)
            except Exception as exc:
                summary.errors += 1
                summary.error_messages.append(f"parse {area_url}: {exc}")
                logger.warning("area parse failed: %s", exc)
                continue
            summary.areas += 1
            for child in page.child_areas:
                if child.url not in visited_areas:
                    area_queue.append(child.url)
            for link in page.routes:
                if not _within_scope(seed_url, link.url):
                    continue
                route_links.setdefault(link.source_entity_id, link)
            logger.info(
                "area %d ok: %d children, %d routes, %d unique route links (queue=%d) %s",
                summary.areas,
                len(page.child_areas),
                len(page.routes),
                len(route_links),
                len(area_queue),
                area_url,
            )
            if limit is not None and len(route_links) >= limit:
                break

        # --- fase 2: fichas de ruta ---
        route_queue: deque[RouteLink] = deque(route_links.values())
        processed_route_ids: set[str] = set()
        written = 0
        while route_queue:
            if limit is not None and summary.route_pages >= limit:
                break
            link = route_queue.popleft()
            if link.source_entity_id in processed_route_ids:
                continue
            processed_route_ids.add(link.source_entity_id)
            try:
                html = await client.get_text(link.url)
            except PoliteHttpError as exc:
                summary.errors += 1
                summary.error_messages.append(str(exc))
                logger.warning("route failed: %s", exc)
                continue
            raw_key = storage.save(SOURCE_NAME, link.url, html)
            try:
                route = parse_route_page(html, link.url)
                route.fill_missing(link)
            except Exception as exc:
                summary.errors += 1
                summary.error_messages.append(f"parse {link.url}: {exc}")
                logger.warning("route parse failed: %s", exc)
                continue
            summary.route_pages += 1
            if engine is not None and source_id is not None:
                obs = _observation_from(route, raw_key, observed_at=started_at)
                with engine.begin() as conn:
                    if record_observation(conn, source_id, obs):
                        written += 1
                    else:
                        summary.unchanged += 1
            if summary.route_pages % 25 == 0:
                logger.info(
                    "routes: %d processed, %d unique links, %d errors",
                    summary.route_pages,
                    len(route_links),
                    summary.errors,
                )
            # Los topos de la ficha pueden enlazar rutas hermanas aún no vistas.
            for extra in parse_topodata_links(html, link.url):
                if extra.source_entity_id in route_links:
                    continue
                if not _within_scope(seed_url, extra.url):
                    continue
                route_links[extra.source_entity_id] = extra
                route_queue.append(extra)

        summary.route_links = len(route_links)
        summary.written = written if engine is not None else None
        if engine is not None and source_id is not None:
            with engine.begin() as conn:
                record_crawl_run(
                    conn,
                    source_id=source_id,
                    scope=seed_url,
                    started_at=started_at,
                    finished_at=datetime.now(UTC),
                    status="completed" if summary.errors == 0 else "partial",
                    pages_processed=summary.areas + summary.route_pages,
                    routes_found=summary.route_links,
                    routes_changed=summary.unchanged,
                    routes_new=written,
                    errors=summary.errors,
                    logs="; ".join(summary.error_messages[:20]) or None,
                )
    finally:
        await client.aclose()
        if engine is not None:
            engine.dispose()

    return summary
