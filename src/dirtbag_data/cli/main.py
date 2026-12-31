"""``dirtbag`` command line interface.

Commands (spec §36):
    dirtbag crawl <scope> [--source ...] [--incremental]
    dirtbag process-fixtures <scope>  # Phase 5: run pipeline with local fixtures
    dirtbag ingest-guidebook <file>   # Phase 5: ingest local guidebook (JSON/CSV/etc)
    dirtbag seed-geo                  # Phase 5: seed geographic hierarchy
    dirtbag status
    dirtbag validate
    dirtbag reconcile
"""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

from dirtbag_data import __version__
from dirtbag_data.config import Settings, load_settings

app = typer.Typer(name="dirtbag", help="DirtBag Data Acquisition CLI", no_args_is_help=True)
console = Console()


def _settings(config: Path | None) -> Settings:
    try:
        return load_settings(config)
    except FileNotFoundError:
        console.print(f"[red]Config file not found:[/red] {config or 'configs/development.yaml'}")
        raise typer.Exit(code=1) from None


def _mask_url(url: str) -> str:
    """Hide credentials of a database URL for display."""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, host = rest.rsplit("@", 1)
    user = creds.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


@app.command()
def status(config: Path | None = typer.Option(None, "--config", help="Path to YAML config")) -> None:
    """Show configuration and module status."""
    settings = _settings(config)
    console.print(f"[bold]dirtbag-data[/bold] v{__version__}")
    console.print(f"database:  {_mask_url(settings.database.url)}")
    console.print(f"raw store: {settings.storage.raw_path}")
    enabled = settings.crawlers.enabled_sources()
    live = [
        name for name, cfg in settings.crawlers.sources.items()
        if cfg.enabled and cfg.live_crawl_enabled
    ]
    console.print(f"sources:   {', '.join(enabled) if enabled else '(none enabled)'}")
    console.print(f"live crawl: {', '.join(live) if live else '(disabled)'}")


@app.command()
def crawl(
    scope: str = typer.Argument(
        ..., help="Seed key from config (e.g. el-salto) or a full https:// URL"
    ),
    source: str = typer.Option("thecrag", "--source", help="Source adapter name"),
    limit: int | None = typer.Option(
        None, "--limit", help="Max route pages to fetch in this run (0 = todas)"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Fetch + parse but write nothing to the database"
    ),
    config: Path | None = typer.Option(None, "--config", help="Path to YAML config"),
) -> None:
    """Crawl an area tree from a seed and store source observations (LIVE)."""
    import asyncio
    import logging

    settings = _settings(config)
    logging.basicConfig(
        level=settings.logging.level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if source != "thecrag":
        console.print(f"[red]Adapter not available:[/red] {source} (only 'thecrag')")
        raise typer.Exit(code=1)
    src_cfg = settings.crawlers.sources.get(source)
    if src_cfg is None:
        console.print(f"[red]Source not in config:[/red] {source}")
        raise typer.Exit(code=1)
    if not src_cfg.live_crawl_enabled:
        console.print(f"[red]Live crawl disabled for source:[/red] {source}")
        console.print("  Set 'live_crawl_enabled: true' in config to enable (requires authorization).")
        raise typer.Exit(code=1)

    if scope.startswith(("http://", "https://")):
        seed_url = scope
    else:
        seed_url = src_cfg.seeds.get(scope)
        if seed_url is None:
            available = ", ".join(sorted(src_cfg.seeds)) or "(none)"
            console.print(
                f"[red]Unknown scope[/red] {scope!r} for {source}. "
                f"Seeds: {available} — or pass a full URL."
            )
            raise typer.Exit(code=1)

    from dirtbag_data.crawlers.thecrag.crawler import crawl_area_tree

    effective_limit = limit if limit is not None and limit > 0 else None
    summary = asyncio.run(
        crawl_area_tree(settings, seed_url, limit=effective_limit, dry_run=dry_run)
    )
    console.print(f"[bold]crawl[/bold] {summary.scope}{' (dry-run)' if dry_run else ''}")
    console.print(
        f"  areas={summary.areas} links={summary.route_links} "
        f"routes={summary.route_pages} written={summary.written} "
        f"unchanged={summary.unchanged} errors={summary.errors}"
    )
    for msg in summary.error_messages[:10]:
        console.print(f"  [yellow]![/yellow] {msg}")
    if summary.errors and summary.route_pages == 0:
        raise typer.Exit(code=1)


@app.command(name="process-fixtures")
def process_fixtures(
    scope: str = typer.Argument(
        ..., help="Seed key from config (e.g. el-salto) — runs with local fixtures"
    ),
    source: str = typer.Option("thecrag", "--source", help="Source adapter name"),
    limit: int | None = typer.Option(
        None, "--limit", help="Max route pages to process"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Fetch + parse but write nothing to the database"
    ),
    config: Path | None = typer.Option(None, "--config", help="Path to YAML config"),
) -> None:
    """Run the full pipeline using LOCAL FIXTURES (no live HTTP). Phase 5 vertical slice."""
    import asyncio

    settings = _settings(config)
    if source != "thecrag":
        console.print(f"[red]Adapter not available:[/red] {source} (only 'thecrag')")
        raise typer.Exit(code=1)
    src_cfg = settings.crawlers.sources.get(source)
    if src_cfg is None:
        console.print(f"[red]Source not in config:[/red] {source}")
        raise typer.Exit(code=1)

    seed_url = src_cfg.seeds.get(scope)
    if seed_url is None:
        available = ", ".join(sorted(src_cfg.seeds)) or "(none)"
        console.print(
            f"[red]Unknown scope[/red] {scope!r} for {source}. "
            f"Seeds: {available}"
        )
        raise typer.Exit(code=1)

    # Use fixture transport from testing module
    from dirtbag_data.crawlers.thecrag.crawler import crawl_area_tree
    from dirtbag_data.testing import get_thecrag_fixture_transport

    transport = get_thecrag_fixture_transport()

    summary = asyncio.run(
        crawl_area_tree(settings, seed_url, limit=limit, dry_run=dry_run, transport=transport, rate_limit_seconds=0.0)
    )
    console.print(f"[bold]process-fixtures[/bold] {summary.scope}{' (dry-run)' if dry_run else ''}")
    console.print(
        f"  areas={summary.areas} links={summary.route_links} "
        f"routes={summary.route_pages} written={summary.written} "
        f"unchanged={summary.unchanged} errors={summary.errors}"
    )
    for msg in summary.error_messages[:10]:
        console.print(f"  [yellow]![/yellow] {msg}")
    if summary.errors and summary.route_pages == 0:
        raise typer.Exit(code=1)


@app.command(name="seed-geo")
def seed_geo(
    config: Path | None = typer.Option(None, "--config", help="Path to YAML config"),
) -> None:
    """Seed geographic hierarchy: Mexico → Nuevo León → El Salto → Las Ánimas (Phase 5)."""

    from sqlalchemy import text

    from dirtbag_data.storage.db import create_db_engine

    settings = _settings(config)
    engine = create_db_engine(settings.database.url)

    with engine.begin() as conn:
        # 1. Country: Mexico
        country_id = conn.execute(
            text("""
                INSERT INTO countries (code, name)
                VALUES ('MX', 'Mexico')
                ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name
                RETURNING id
            """)
        ).scalar_one()
        console.print(f"[green]Country:[/green] Mexico (id={country_id})")

        # 2. State: Nuevo León
        state_id = conn.execute(
            text("""
                INSERT INTO states (country_id, code, name)
                VALUES (:country_id, 'NL', 'Nuevo León')
                ON CONFLICT (country_id, code) DO UPDATE SET name = EXCLUDED.name
                RETURNING id
            """),
            {"country_id": country_id}
        ).scalar_one()
        console.print(f"[green]State:[/green] Nuevo León (id={state_id})")

        # 3. Zone: El Salto
        zone_id = conn.execute(
            text("""
                INSERT INTO zones (state_id, name, slug, description, location)
                VALUES (:state_id, 'El Salto', 'el-salto',
                    'Cañones de basalto columnar esculpidos por el río. Paredes de hasta 300 m.',
                    ST_SetSRID(ST_MakePoint(-100.2430, 25.3880), 4326))
                ON CONFLICT (state_id, slug) DO UPDATE SET
                    name = EXCLUDED.name,
                    description = EXCLUDED.description,
                    location = EXCLUDED.location
                RETURNING id
            """),
            {"state_id": state_id}
        ).scalar_one()
        console.print(f"[green]Zone:[/green] El Salto (id={zone_id})")

        # 4. Sector: Las Ánimas
        sector_id = conn.execute(
            text("""
                INSERT INTO sectors (zone_id, name, slug, description, location)
                VALUES (:zone_id, 'Las Ánimas', 'las-animas',
                    'Sector principal de El Salto con rutas de deportiva.',
                    ST_SetSRID(ST_MakePoint(-100.239041, 25.394583), 4326))
                ON CONFLICT (zone_id, slug) DO UPDATE SET
                    name = EXCLUDED.name,
                    description = EXCLUDED.description,
                    location = EXCLUDED.location
                RETURNING id
            """),
            {"zone_id": zone_id}
        ).scalar_one()
        console.print(f"[green]Sector:[/green] Las Ánimas (id={sector_id})")

        # 5. Additional sectors from The Crag hierarchy
        sectors_data = [
            ("La Boca", "la-boca", "Sector La Boca", -100.230321, 25.386276),
            ("Los Delirios", "los-delirios", "Sector Los Delirios", -100.190472, 25.382859),
            ("Chileros", "chileros", "Sector Chileros", -100.306221, 25.385990),
            ("La Psicodelia", "la-psicodelia", "Sector La Psicodelia", -100.246709, 25.394314),
        ]
        for name, slug, desc, lng, lat in sectors_data:
            conn.execute(
                text("""
                    INSERT INTO sectors (zone_id, name, slug, description, location)
                    VALUES (:zone_id, :name, :slug, :desc, ST_SetSRID(ST_MakePoint(:lng, :lat), 4326))
                    ON CONFLICT (zone_id, slug) DO UPDATE SET
                        name = EXCLUDED.name,
                        description = EXCLUDED.description,
                        location = EXCLUDED.location
                """),
                {"zone_id": zone_id, "name": name, "slug": slug, "desc": desc, "lng": lng, "lat": lat}
            )
            console.print(f"  [green]Sector:[/green] {name}")

    console.print("[bold green]✓[/bold green] Geographic hierarchy seeded successfully")


@app.command()
def validate(config: Path | None = typer.Option(None, "--config")) -> None:
    """Validate the canonical dataset (pending Phase 2/3 integration)."""
    _settings(config)
    console.print("[yellow]Not implemented yet[/yellow]: validate — pending canonical model.")
    raise typer.Exit(code=2)


@app.command()
def reconcile(config: Path | None = typer.Option(None, "--config")) -> None:
    """Reconcile source observations into canonical routes (pending Phase 10)."""
    _settings(config)
    console.print("[yellow]Not implemented yet[/yellow]: reconcile — pending Phase 10.")
    raise typer.Exit(code=2)


@app.command(name="ingest-guidebook")
def ingest_guidebook(
    file_path: Path = typer.Argument(..., help="Path to guidebook file (JSON, CSV, etc.)"),
    source_id: str = typer.Option(..., "--source-id", help="Unique source identifier"),
    source_type: str = typer.Option("json", "--type", help="File type: json, csv, etc."),
    parser_type: str = typer.Option("auto", "--parser", help="Parser: auto, json, pitumarca"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Parse but don't write to database"),
    config: Path | None = typer.Option(None, "--config", help="Path to YAML config"),
) -> None:
    """Ingest a local guidebook document into the pipeline (Phase 5).

    Example:
        dirtbag ingest-guidebook ./data/pitumarca_routes.json --source-id pitumarca-guidebook-2024 --parser pitumarca
    """
    if not file_path.exists():
        console.print(f"[red]File not found:[/red] {file_path}")
        raise typer.Exit(code=1)

    settings = _settings(config)

    from dirtbag_data.crawlers.guidebook import (
        GuidebookIngestor,
        GuidebookSource,
        JsonGuidebookParser,
        PitumarcaGuidebookParser,
    )

    source = GuidebookSource(
        source_id=source_id,
        source_type=source_type,
        file_path=file_path,
        metadata={"ingested_at": "auto", "cli": True},
    )

    ingestor = GuidebookIngestor(settings)

    # Select parser
    if parser_type == "pitumarca" or "pitumarca" in source_id.lower():
        parser = PitumarcaGuidebookParser()
    else:
        parser = JsonGuidebookParser()

    result = ingestor.ingest(source, parser, dry_run=dry_run)

    console.print(f"[bold]ingest-guidebook[/bold] {result['file']} ({'dry-run' if dry_run else 'live'})")
    console.print(f"  parsed={result['routes_parsed']} valid={result['routes_valid']} "
                  f"written={result['written']} unchanged={result['unchanged']} errors={result['errors']}")
    console.print(f"  raw_key={result['raw_key']}")

    if result['errors'] > 0:
        raise typer.Exit(code=1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
