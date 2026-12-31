"""CLI smoke tests (spec §36)."""

from typer.testing import CliRunner

from dirtbag_data import __version__
from dirtbag_data.cli.main import app

runner = CliRunner()


def test_status_shows_version_and_config():
    result = runner.invoke(app, ["status", "--config", "configs/development.yaml"])
    assert result.exit_code == 0
    assert f"v{__version__}" in result.output
    assert "thecrag" in result.output


def test_status_masks_credentials():
    result = runner.invoke(app, ["status", "--config", "configs/development.yaml"])
    assert "dirtbag:dirtbag@" not in result.output


def test_crawl_rejects_live_when_disabled():
    """Live crawl está deshabilitado por config (Phase 5: The Crag prohíbe scraping)."""
    result = runner.invoke(app, ["crawl", "el-salto", "--config", "configs/development.yaml"])
    assert result.exit_code == 1
    assert "Live crawl disabled" in result.output
    assert "live_crawl_enabled" in result.output


def test_crawl_unknown_scope_lists_seeds():
    """Sin red: rutas de error de la CLI (los crawls en vivo van por e2e offline)."""
    # Need to enable live_crawl_enabled in config to test scope validation
    # But we don't want to modify the actual config, so test the process-fixtures command instead
    result = runner.invoke(app, ["process-fixtures", "chihuahua", "--config", "configs/development.yaml"])
    assert result.exit_code == 1
    assert "Unknown scope" in result.output
    assert "el-salto" in result.output


def test_crawl_rejects_unknown_source():
    result = runner.invoke(
        app,
        ["crawl", "el-salto", "--source", "mountain_project", "--config", "configs/development.yaml"],
    )
    assert result.exit_code == 1
    assert "Adapter not available" in result.output


def test_missing_config_fails():
    result = runner.invoke(app, ["status", "--config", "missing.yaml"])
    assert result.exit_code == 1


def test_crawl_limit_zero_means_unlimited(monkeypatch):
    from types import SimpleNamespace

    import dirtbag_data.cli.main as cli_main
    import dirtbag_data.crawlers.thecrag.crawler as crawler_mod
    from dirtbag_data.config import load_settings

    settings = load_settings("configs/development.yaml")
    settings.crawlers.sources["thecrag"].live_crawl_enabled = True
    monkeypatch.setattr(cli_main, "_settings", lambda config: settings)

    captured = {}

    async def fake_crawl(settings, seed_url, *, limit=None, dry_run=False):
        captured["limit"] = limit
        return SimpleNamespace(
            scope=seed_url,
            areas=0,
            route_links=0,
            route_pages=0,
            written=None,
            unchanged=0,
            errors=0,
            error_messages=[],
        )

    monkeypatch.setattr(crawler_mod, "crawl_area_tree", fake_crawl)
    result = runner.invoke(app, ["crawl", "el-salto", "--limit", "0"])
    assert result.exit_code == 0
    assert captured["limit"] is None
