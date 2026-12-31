"""Tests del parser de The Crag contra fixtures reales capturados.

No hay red: todos los casos usan HTML estático de tests/fixtures/thecrag/.
"""

from dirtbag_data.crawlers.thecrag.parser import (
    parse_area_page,
    parse_route_page,
    parse_topodata_links,
)
from dirtbag_data.models.records import RouteLink
from dirtbag_data.normalization.grades import GradeSystem
from tests.conftest import load_fixture


def test_root_area_counts():
    page = parse_area_page(
        load_fixture("el_salto_area.html"),
        "https://www.thecrag.com/en/climbing/mexico/el-salto",
    )
    assert len(page.routes) == 18
    assert len(page.child_areas) == 12


def test_first_row_decoded():
    page = parse_area_page(
        load_fixture("el_salto_area.html"),
        "https://www.thecrag.com/en/climbing/mexico/el-salto",
    )
    first = page.routes[0]
    assert first.source_entity_id == "6411281955"
    assert first.name == "Floyd el rosa"
    assert first.grade_value == "5.9"
    assert first.grade_system is GradeSystem.YDS
    assert first.discipline == "sport"
    # path del tr title desescapado dos veces: "El Salto / Cañon de San Cristobal / ..."
    assert first.area_path[0] == "El Salto"
    assert "Cañón de San Cristobal" in first.area_path
    assert first.url.endswith("/route/6411281955")


def test_child_areas():
    page = parse_area_page(
        load_fixture("el_salto_area.html"),
        "https://www.thecrag.com/en/climbing/mexico/el-salto",
    )
    delirios = next(c for c in page.child_areas if c.source_entity_id == "9288277437")
    assert delirios.name == "Los Delirios"
    assert delirios.route_count == 27
    # el enlace de nombre NO lleva /locate (ese es el de la ventana de mapa)
    assert delirios.url.endswith("/area/9288277437")
    assert "/locate" not in delirios.url


def test_leaf_area_expands_routes_from_topodata():
    page = parse_area_page(
        load_fixture("area_9288353292.html"),
        "https://www.thecrag.com/en/climbing/mexico/el-salto/area/9288353292",
    )
    # La tabla solo lista 3 destacadas, pero data-topodata contiene las 18 rutas.
    assert len(page.routes) == 18
    assert len({r.source_entity_id for r in page.routes}) == 18
    assert page.routes[0].source_entity_id == "9288615810"
    assert page.routes[0].grade_value == "5.11c"
    assert any(r.source_entity_id == "9367151625" for r in page.routes)
    assert page.child_areas == []


def test_route_page_topodata_discovers_siblings():
    url = "https://www.thecrag.com/en/climbing/mexico/el-salto/route/11939401"
    links = parse_topodata_links(load_fixture("route_11939401.html"), url)
    by_id = {link.source_entity_id: link for link in links}
    assert len(by_id) == 5
    assert by_id["416155383"].name == "Dirty White Scorpion"
    assert by_id["416155383"].grade_value == "5.12d"
    assert by_id["416155383"].grade_system is GradeSystem.YDS
    assert by_id["11939605"].name == "Echando Raíces"


def test_child_area_tolerates_whitespace_in_link():
    html = """
    <div class="area" data-nid="7075179579" data-last-unarchived="1">
      <div class="name"><a href="/en/climbing/mexico/el-salto/area/7075179579">
        <span class="primary-node-name">La Gloria</span></a>
      </div>
      <div class="stats"><div class="routes">2</div></div>
    </div>
    """
    page = parse_area_page(html, "https://www.thecrag.com/en/climbing/mexico/el-salto")
    assert len(page.child_areas) == 1
    child = page.child_areas[0]
    assert child.source_entity_id == "7075179579"
    assert child.name == "La Gloria"
    assert child.route_count == 2
    assert child.url.endswith("/area/7075179579")


def test_area_supports_multigrade_and_unknown_grade():
    html = """
    <table>
      <tr title="1 ascent - El Salto">
        <td class="g">5.14a/b</td>
        <td class="rt"><span class="route"><a href="/en/climbing/mexico/el-salto/route/123">Ruta multigrado</a></span></td>
        <td class="s sport"></td>
      </tr>
      <tr title="1 ascent - El Salto">
        <td class="g">A2</td>
        <td class="rt"><span class="route"><a href="/en/climbing/mexico/el-salto/route/124">Ruta aid</a></span></td>
        <td class="s aid"></td>
      </tr>
    </table>
    """
    page = parse_area_page(html, "https://www.thecrag.com/en/climbing/mexico/el-salto")
    assert len(page.routes) == 2
    assert page.routes[0].grade_value == "5.14a/b"
    assert page.routes[0].grade_system is GradeSystem.YDS
    # Un grado no reconocido conserva el valor original sin romper el crawl.
    assert page.routes[1].grade_value == "A2"
    assert page.routes[1].grade_system is None


def test_route_page_full_ficha():
    url = "https://www.thecrag.com/en/climbing/mexico/el-salto/route/11939401"
    route = parse_route_page(load_fixture("route_11939401.html"), url)
    assert route.source_entity_id == "11939401"
    assert route.name == "Alien Tufa"
    assert route.grade_value == "5.11c"
    assert route.grade_system is GradeSystem.YDS  # hint "Set using US grade config"
    assert route.length_raw == "28m"
    assert route.length_m == 28.0
    assert route.latitude == 25.39458320761
    assert route.longitude == -100.23904078036
    assert route.discipline == "sport"
    assert route.status == "unknown"
    assert route.area_path == [
        "North America",
        "Mexico",
        "Nuevo León",
        "El Salto",
        "Cañón de San Cristobal",
        "Las Ánimas",
    ]


def test_route_page_requires_route_id():
    import pytest

    with pytest.raises(ValueError, match="no /route/"):
        parse_route_page("<html></html>", "https://www.thecrag.com/en/climbing/mexico")


def test_route_page_without_grade_keeps_route_and_fills_from_link():
    url = "https://www.thecrag.com/en/climbing/mexico/el-salto/route/9424205187"
    route = parse_route_page('<span itemprop="name">Mandragora</span>', url)
    assert route.name == "Mandragora"
    assert route.grade_value == ""
    assert route.grade_system is None

    link = RouteLink(
        source_entity_id="9424205187",
        url=url,
        name="Mandragora",
        grade_value="5.11a",
        grade_system=GradeSystem.YDS,
    )
    route.fill_missing(link)
    assert route.grade_value == "5.11a"
    assert route.grade_system is GradeSystem.YDS
