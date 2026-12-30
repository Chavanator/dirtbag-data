"""Fixture loader for CLI and tests (Phase 5: local fixture processing)."""

from __future__ import annotations

from pathlib import Path

import httpx

FIXTURES_DIR = Path(__file__).parent.parent.parent.parent / "tests" / "fixtures" / "thecrag"


def load_fixture(name: str) -> str:
    """Load a fixture file from tests/fixtures/thecrag/."""
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


# Fixture mapping for The Crag El Salto vertical slice
THECRAG_EL_SALTO_FIXTURES = {
    "https://www.thecrag.com/en/climbing/mexico/el-salto": "el_salto_area.html",
    "/en/climbing/mexico/el-salto/area/9288277437": "area_9288277437.html",
    "/en/climbing/mexico/el-salto/area/9288353292": "area_9288353292.html",
    "/en/climbing/mexico/el-salto/route/11939401": "route_11939401.html",
}


def get_thecrag_fixture_transport() -> httpx.MockTransport:
    """Return an httpx.MockTransport serving The Crag El Salto fixtures."""
    _FIXTURES = THECRAG_EL_SALTO_FIXTURES
    SEED = "https://www.thecrag.com/en/climbing/mexico/el-salto"

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/en/climbing/mexico/el-salto":
            return httpx.Response(200, text=load_fixture(_FIXTURES[SEED]))
        for suffix, name in _FIXTURES.items():
            if suffix != SEED and path == suffix:
                return httpx.Response(200, text=load_fixture(name))
        if "/route/" in path:
            return httpx.Response(200, text=load_fixture("route_11939401.html"))
        return httpx.Response(404)

    return httpx.MockTransport(_handler)