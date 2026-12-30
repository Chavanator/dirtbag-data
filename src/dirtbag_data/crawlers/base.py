"""Base adapter interface for data sources (Phase 5: generic adapter for legal sources).

Each source implements this interface. The core pipeline never knows source internals.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from dirtbag_data.config import Settings
from dirtbag_data.models.records import AreaPage, ParsedRoute, RouteLink
from dirtbag_data.pipeline.change_detection import content_hash
from dirtbag_data.storage.observations import ObservationInput
from dirtbag_data.storage.raw import LocalRawStorage


@dataclass
class CrawlSummary:
    scope: str
    areas: int = 0
    route_links: int = 0
    route_pages: int = 0
    written: int | None = None
    unchanged: int = 0
    errors: int = 0
    error_messages: list[str] = None

    def __post_init__(self):
        if self.error_messages is None:
            self.error_messages = []

    def as_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "areas": self.areas,
            "route_links": self.route_links,
            "route_pages": self.route_pages,
            "written": self.written,
            "unchanged": self.unchanged,
            "errors": self.errors,
        }


class BaseCrawler(ABC):
    """Base class for source adapters.

    Each source implements:
    - discover_areas: BFS/DFS traversal of area tree
    - parse_area_page: extract RouteLinks and child areas
    - parse_route_page: extract full route data
    - build_seed_urls: from config seeds
    """

    SOURCE_NAME: str = "base"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.storage = LocalRawStorage(settings.storage.raw_path)
        self.client = self._create_client()

    @abstractmethod
    def _create_client(self) -> httpx.AsyncClient:
        """Create HTTP client with source-specific settings."""
        ...

    @abstractmethod
    def get_seed_urls(self) -> dict[str, str]:
        """Return mapping of scope_key -> seed_url from config."""
        ...

    @abstractmethod
    async def parse_area_page(self, html: str, url: str) -> AreaPage:
        """Parse an area listing page into routes + child areas."""
        ...

    @abstractmethod
    async def parse_route_page(self, html: str, url: str) -> ParsedRoute:
        """Parse a route detail page into ParsedRoute."""
        ...

    def _observation_from(self, route: ParsedRoute, raw_key: str, observed_at: datetime) -> ObservationInput:
        """Convert ParsedRoute to ObservationInput (can be overridden)."""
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
                grade_value=route.grade_value,
                grade_system=route.grade_system.value if route.grade_system else None,
                length_m=route.length_m,
                latitude=route.latitude,
                longitude=route.longitude,
                status=route.status,
            ),
            raw_object_key=raw_key,
            observed_at=observed_at,
        )

    async def crawl(
        self,
        scope_key: str,
        *,
        limit: int | None = None,
        dry_run: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limit_seconds: float | None = None,
    ) -> CrawlSummary:
        """Main crawl entry point. Can be overridden for custom logic."""
        # Default implementation uses BFS area tree traversal
        # Subclasses can override entirely if needed
        from dirtbag_data.storage.observations import (
            ensure_source,
            record_crawl_run,
            record_observation,
        )

        if transport is not None:
            self.client = self._create_client()
            self.client._transport = transport
        if rate_limit_seconds is not None:
            self.client.rate_limit_seconds = rate_limit_seconds

        summary = CrawlSummary(scope=scope_key)
        seed_url = self.get_seed_urls().get(scope_key)
        if not seed_url:
            raise ValueError(f"Unknown scope: {scope_key}")

        engine = None
        started_at = datetime.now()
        try:
            from dirtbag_data.storage.db import create_db_engine
            if not dry_run:
                engine = create_db_engine(self.settings.database.url)
                conn_cm = engine.begin()
            else:
                from contextlib import nullcontext
                conn_cm = nullcontext()

            with conn_cm as conn:
                source_id = None
                if conn is not None:
                    source_id = ensure_source(
                        conn,
                        name=self.SOURCE_NAME,
                        base_url=self.settings.crawlers.sources[self.SOURCE_NAME].base_url,
                    )

                # BFS area discovery
                area_queue = [seed_url]
                visited_areas = set()
                route_links: dict[str, RouteLink] = {}

                while area_queue:
                    area_url = area_queue.pop(0)
                    if area_url in visited_areas:
                        continue
                    visited_areas.add(area_url)

                    try:
                        html = await self.client.get_text(area_url)
                    except Exception as exc:
                        summary.errors += 1
                        summary.error_messages.append(f"area {area_url}: {exc}")
                        continue

                    self.storage.save(self.SOURCE_NAME, area_url, html)
                    page = await self.parse_area_page(html, area_url)
                    summary.areas += 1

                    for child in page.child_areas:
                        if child.url not in visited_areas:
                            area_queue.append(child.url)

                    for link in page.routes:
                        route_links.setdefault(link.source_entity_id, link)

                    if limit is not None and len(route_links) >= limit:
                        break

                summary.route_links = len(route_links)

                # Route detail pages
                written = 0
                for link in route_links.values():
                    if limit is not None and summary.route_pages >= limit:
                        break
                    try:
                        html = await self.client.get_text(link.url)
                    except Exception as exc:
                        summary.errors += 1
                        summary.error_messages.append(f"route {link.url}: {exc}")
                        continue

                    raw_key = self.storage.save(self.SOURCE_NAME, link.url, html)
                    route = await self.parse_route_page(html, link.url)
                    route.fill_missing(link)
                    summary.route_pages += 1

                    if conn is None:
                        continue  # dry-run

                    obs = self._observation_from(route, raw_key, observed_at=started_at)
                    if record_observation(conn, source_id, obs):
                        written += 1
                    else:
                        summary.unchanged += 1

                summary.written = written if conn is not None else None

                if conn is not None and source_id is not None:
                    record_crawl_run(
                        conn,
                        source_id=source_id,
                        scope=seed_url,
                        started_at=started_at,
                        finished_at=datetime.now(),
                        status="completed" if summary.errors == 0 else "partial",
                        pages_processed=summary.areas + summary.route_pages,
                        routes_found=summary.route_links,
                        routes_changed=summary.unchanged,
                        routes_new=written,
                        errors=summary.errors,
                        logs="; ".join(summary.error_messages[:20]) or None,
                    )
        finally:
            await self.client.aclose()
            if engine is not None:
                engine.dispose()

        return summary