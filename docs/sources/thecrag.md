# Fuente: The Crag (thecrag.com)

Estado: **adaptador implementado (Phase 4)** · `src/dirtbag_data/crawlers/thecrag/`
Crawl en vivo activo vía GitHub Actions (ver `docs/12-deployment.md`). Validado
con fixtures + `httpx.MockTransport` y contra la web real.

## Permisos

- `robots.txt`: **sin `Disallow`** (solo reglas `Noindex` de SEO) → crawling permitido.
- Sitemap: `/sitemap-index.xml` → meses `sitemap-YYYY-MM.xml` + `sitemap-older-c01..c03`.
  Los "older" contienen URLs de **áreas**; los meses solo URLs cambiadas en el mes.
- ToS: requieren revisión antes de producción (ver `docs/12-deployment.md`).
- Cortesía: UA `DirtBagBot/0.1 (+https://dirtbag.vercel.app)` y rate ≥ 1.5 s
  (config `http.rate_limit_seconds`; **4 s en producción** para sostener el
  crawl completo), manejado por `crawlers/http.py`.
- Anti-bot: ante `403`/`429` transitorios (Cloudflare) se reintenta con espera
  larga (respeta `Retry-After`; por defecto 30–180 s con rate limit activo).
  Validado en vivo (13 páginas a 3 s, 0 errores); el crawl completo usa 4 s.

## Descubrimiento

| Vía | Resultado |
|---|---|
| Páginas de área | filas destacadas + `data-topodata` (rutas del topo) + sub-áreas (grafo completo) |
| Páginas de ruta | ficha + `data-topodata` (rutas hermanas del mismo topo) |
| `/routes/at/...`, `with-grade/...` | bloqueado (login/Cloudflare) |
| `/directory` | 403/503 |
| Sitemaps | `older` solo trae áreas; los meses solo páginas cambiadas (sin inventario de rutas) |

Estrategia adoptada: **BFS por el árbol de áreas** desde un seed
(`configs/*.yaml → crawlers.sources.thecrag.seeds`). Cada página de área aporta
sus filas destacadas, las rutas dibujadas en sus topografías embebidas
(`data-topodata`, JSON público) y sus hijos; cada ficha de ruta puede añadir
rutas hermanas de su topo. Las rutas se filtran al prefijo de la zona del seed
para no salir de El Salto.

Cobertura: todo lo que el árbol de áreas y los topos exponen sin sesión. El
Salto declara ~605 rutas en 12 sub-áreas principales (dic 2026); el crawl
completo (`--limit 0`, por defecto en el workflow) recorre todo el árbol. Las
rutas que no aparecen ni en tablas ni en topos públicos siguen requiriendo
sesión/guía y quedan fuera por diseño.

## URLs

- Seed: `https://www.thecrag.com/en/climbing/mexico/el-salto`
- Sub-área: `…/el-salto/area/<nid>` (el enlace de nombre NO lleva `/locate`)
- Ruta: `…/el-salto/route/<id>` → id extraído de la URL

## Selectores (confirmados con fixtures en `tests/fixtures/thecrag/`)

Página de área:

- Fila: `<tr title=" N ascents - path">` + `<td class="g">5.9</td>` +
  `<td class="rt"><span class="route"><a href="…/route/<id>">★… nombre</a>` +
  `<td class="s sport"></td>`.
- El `title` trae entidades **dobles** (`&amp;nbsp;`, `&amp;#8250;`) → desescapar
  dos veces, partir por `›` (U+203A) → `area_path`.
- Hijos: `<div class="area" data-nid="<id>">` → nombre en
  `span.primary-node-name`, conteo en `div.routes` (tolerando espacios/saltos
  dentro del `<a>`).
- Topos: `data-topodata='[{...}]'` → JSON con `id`, `name`, `grade`, `style`,
  `url` de cada ruta del topo (público, sin login). Se añade a las filas de la
  tabla sin duplicar `id`.

Página de ruta:

- Nombre: `span[itemprop=name]` dentro de `h1` (fallback: `<title>`).
- Grado: `span.grade[title="Set using US grade config"]` → hint de sistema
  (US→YDS); el valor se conserva **tal cual** (spec).
- Largo: `<strong>Length:</strong> 28m` → `normalization/lengths.py` (m/ft).
- Coords: `meta place:location:latitude|longitude`.
- Disciplina: `title="Filter to N sport routes"` o `<title>… Sport climb in …`.
- Breadcrumb: `span.crumb__long` (último crumb = la ruta → se descarta).

## Limitaciones conocidas

- Las tablas de área listan solo destacados (ej.: Nebulosidad declara 18 rutas
  y lista 3), pero `data-topodata` suele recuperar el resto del topo; sin login
  puede quedar alguna ruta no expuesta en tablas/topos.
- Las fichas sin grado visible (p. ej. proyectos) no se descartan: se guarda
  `grade_value` vacío y, si el enlace de área/topo traía grado, se completa
  desde ahí. El valor original nunca se modifica ni se convierte a adivinar.
- Grados multigrado tipo `5.14a/b`, `7a+/b` o `V5/6` se detectan como su
  sistema; un grado no reconocido conserva el valor original con
  `grade_system=null` (no rompe el crawl).
- Errores por página (404/5xx **y** errores de parseo) **no abortan** el crawl:
  se cuentan y se sigue (`crawl_runs.status = 'partial'` si hubo errores).
- Idempotencia: `ON CONFLICT (source_id, source_entity_id, content_hash) DO
  NOTHING` — re-crawlear sin cambios escribe 0 filas.
