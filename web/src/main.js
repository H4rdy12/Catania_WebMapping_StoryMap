import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
// MapLibre v6 runs tile parsing in a separate worker file. `?url` makes Vite copy
// it into the build and gives us its final URL (without this the map stays blank).
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import { PMTiles, Protocol } from 'pmtiles';

import palette from '../../config/palette.json';
import musicConfig from '../../config/music.json';
import { MusicPlayer, pickTrack } from './music.js';
import { MusicBoxControl } from './music-box.js';
import { buildStyle } from './style.js';
import { addTownMarkers } from './markers.js';
import { addCatanFurniture } from './furniture/catan-furniture.js';
import { addCatanDirections } from './directions/catan-directions.js';
import './directions/catan-directions.css';
import './app.css';

maplibregl.setWorkerUrl(workerUrl);

// Register pmtiles:// once, so sources can point straight at .pmtiles files.
const protocol = new Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile);

// Resolve relative to the page, so it works locally and under /<repo>/ on GitHub Pages.
const asset = (path) => new URL(path, document.baseURI).href;
const tilesUrl = (name) => asset(`tiles/${name}.pmtiles`);

let journey = null; // the journey planner, once its route graph has loaded

const params = new URLSearchParams(location.search);
const DEBUG = params.has('debug');

// The paper sheet: the map is printed on it and stops at the edge of the world
// (`meta.sheet`, cut where the edge-of-the-world bands begin, so the open ocean
// beyond is left off). The paper's torn edge sits a little outside the sheet; the
// view may go this far past it so that, fully zoomed out, the whole sheet shows
// with a sliver of table around it.
const SHEET_MARGIN = 0.02; // fraction of the sheet's width / height on each side

// Sea creatures: where they swim (lng, lat) and their lore, shown in the same
// parchment card as the other popups. Positions are provisional.
const CREATURES = [
  { id: 'mermaid', lngLat: [-1.15, -0.45], title: 'The Mermaid of the Western Reef', lore: 'Sailors say she sings before a storm.' },
  { id: 'serpent', lngLat: [0.55, -0.97], title: 'The Eastern Sea Serpent', lore: 'Three humps, never four. Give it a wide berth.' },
];

async function init() {
  const sharedSpot = location.hash; // read before the map rewrites it
  const meta = await fetch(asset('tiles/meta.json')).then((r) => {
    if (!r.ok) throw new Error('tiles/meta.json not found — run `make tiles` first.');
    return r.json();
  });

  // Older meta.json files have no `sheet`: fall back to the whole world.
  const sheet = meta.sheet ?? meta.bounds;
  const [minx, miny, maxx, maxy] = sheet;
  const padX = (maxx - minx) * SHEET_MARGIN;
  const padY = (maxy - miny) * SHEET_MARGIN;
  // Sheet plus the paper's margin: the furthest the view can go.
  const worldBounds = [[minx - padX, miny - padY], [maxx + padX, maxy + padY]];

  // Close-up relief from the 5 m height map and the 1 m coastline, if they've been built
  // (make dem5 / make coast, then make tiles).
  const [reliefDetail, coastDetail, canopy, forests, landcover, pasture, farmland, farm, water, brick, brickworks] =
    await Promise.all(
    ['relief5', 'coast', 'canopy', 'forest', 'landcover', 'pasture', 'farmland', 'farm', 'water', 'brick', 'brickworks']
      .map((name) => hasArchive(tilesUrl(name))));

  const map = new maplibregl.Map({
    container: 'map',
        style: buildStyle(palette, tilesUrl, { reliefDetail, coastDetail, canopy, forests, landcover, pasture, farmland, farm, water, brick, brickworks }),
    bounds: worldBounds,
    // Hard limit: the view can never go past the edge of the paper.
    maxBounds: worldBounds,
    minZoom: meta.minzoom,
    maxZoom: meta.maxzoom,
    renderWorldCopies: false,
    attributionControl: { compact: true, customAttribution: 'A fictional world' },
    hash: true, // URL keeps zoom/position — handy for sharing a spot
  });

  // Town markers (hexagons) are drawn the first time a layer asks for them.
  addTownMarkers(map);

  // Hard zoom-out limit: the zoom at which the whole sheet just fits on screen.
  // The pan limit is that zoomed-out view itself, so the sheet is never clipped
  // whatever the window's shape (the spare width or height shows as table).
  // Recalculated when the window changes size.
  const lockMinZoom = () => {
    map.setMaxBounds(null);
    map.setMinZoom(null);
    const fit = map.cameraForBounds(worldBounds, { padding: 0 });
    const zoom = Math.max(meta.minzoom, fit.zoom);
    const { clientWidth: w, clientHeight: h } = map.getContainer();
    const worldPx = 512 * 2 ** zoom;
    const c = maplibregl.MercatorCoordinate.fromLngLat(fit.center);
    const sw = new maplibregl.MercatorCoordinate(c.x - w / 2 / worldPx, c.y + h / 2 / worldPx).toLngLat();
    const ne = new maplibregl.MercatorCoordinate(c.x + w / 2 / worldPx, c.y - h / 2 / worldPx).toLngLat();
    map.setMaxBounds([sw, ne]);
    map.setMinZoom(zoom);
  };
  lockMinZoom();
  map.on('resize', lockMinZoom);
  // Start on the whole sheet (unless the URL already names a spot).
  if (!sharedSpot) map.jumpTo(map.cameraForBounds(worldBounds, { padding: 0 }));

  // Zoom buttons only: the compass and scale bar are printed on the paper (furniture).
  // Bottom-left keeps the screen buttons clear of the printed title and compass.
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-left');
  map.touchZoomRotate.disableRotation();
  map.dragRotate.disable();
  if (DEBUG) map.showTileBoundaries = true;

  // Zoom readout: useful while tuning which features appear when.
  const zoomEl = document.getElementById('zoom');
  const showZoom = () => (zoomEl.textContent = `z ${map.getZoom().toFixed(1)}`);
  map.on('zoom', showZoom);
  map.on('load', showZoom);

  // Paper sheet, border, title, compass, scale bar and sea creatures, printed on
  // the map so they pan and zoom with it. Added last so it sits on top of everything.
  map.on('load', () => {
    addCatanFurniture(map, {
      maplibregl,
      sheet,
      limitPan: false, // the map's own maxBounds above already does this
      title: 'Catan',
      subtitle: 'Traveller\u2019s guide',
      creatures: CREATURES.map((c) => ({ id: c.id, lngLat: c.lngLat, lore: card(c.title, c.lore, 'creature') })),
      popupClassName: 'atlas-popup',
    });

    // Hexle Maps: the brass compass (bottom-left) opens the journey planner.
    addCatanDirections(map, { maplibregl, url: asset('tiles/routing.json') })
      .then((j) => { journey = j; window.journey = j; })
      .catch((err) => console.warn('Journey planner unavailable:', err.message));
  });

  setupHover(map);
  setupPopups(map);
  setupMusic(map);
  window.map = map; // for poking at in the browser console
}

function setupMusic(map) {
  let control;
  const player = new MusicPlayer(musicConfig, asset, () => control?.render());
  control = new MusicBoxControl(player);
  map.addControl(control, 'bottom-left');

  // Re-pick the track whenever the view settles (after a pan, zoom or fly-to).
  const update = () => player.play(pickTrack(map, musicConfig));
  map.on('moveend', update);
  map.on('idle', update); // first load, and once new tiles have rendered
}

function setupHover(map) {
  let hovered = null;
  const clear = () => {
    if (hovered !== null) map.setFeatureState({ source: 'world', sourceLayer: 'regions', id: hovered }, { hover: false });
    hovered = null;
  };
  map.on('mousemove', 'regions-fill', (e) => {
    const f = e.features[0];
    if (hovered !== f.id) {
      clear();
      hovered = f.id;
      map.setFeatureState({ source: 'world', sourceLayer: 'regions', id: hovered }, { hover: true });
    }
    map.getCanvas().style.cursor = 'pointer';
  });
  map.on('mouseleave', 'regions-fill', () => {
    clear();
    map.getCanvas().style.cursor = '';
  });
}

function setupPopups(map) {
  const popup = new maplibregl.Popup({ maxWidth: '280px', className: 'atlas-popup' });

  map.on('click', (e) => {
    if (journey?.isPicking()) return; // clicks are choosing A and B for the journey planner
    const [place] = map.queryRenderedFeatures(e.point, {
      layers: ['cities-hex', 'settlements-hex', 'cities-label', 'settlements-label'],
    });
    if (place) {
      popup.setLngLat(place.geometry.coordinates).setHTML(placeCard(place.properties)).addTo(map);
      return;
    }
    const [route] = map.queryRenderedFeatures(e.point, {
      layers: ['stops', 'crossings', 'roads', 'paths-trail', 'paths-desert', 'paths-walk', 'waterways-boat',
        'waterways-ferry', 'waterways-sea'],
    });
    if (route) {
      popup.setLngLat(e.lngLat).setHTML(routeCard(route)).addTo(map);
      return;
    }
    const [port] = map.queryRenderedFeatures(e.point, { layers: ['ports-circle', 'ports-label'] });
    if (port) {
      const p = port.properties;
      const what = p.kind === 'harbour'
        ? `A natural harbour in a sheltered cove, serving ${escapeHtml(p.town)}`
        : `${p.ratio === '3:1' ? 'Trade any 3 goods for 1' : `Trade 2 ${escapeHtml(p.resource)} for 1 of anything`}` +
          `<br>Trade port of ${escapeHtml(p.town)}`;
      const title = has(p.name) ? p.name : p.kind === 'harbour' ? `${escapeHtml(p.town)} Harbour` : `${p.ratio} Trade Port`;
      popup.setLngLat(port.geometry.coordinates).setHTML(card(title, what, 'port')).addTo(map);
      return;
    }
    const [wood] = map.getLayer('forest-hit') ? map.queryRenderedFeatures(e.point, { layers: ['forest-hit'] }) : [];
    if (wood) {
      popup.setLngLat(e.lngLat).setHTML(forestCard(wood.properties)).addTo(map);
      return;
    }
    const [region] = map.queryRenderedFeatures(e.point, { layers: ['regions-fill'] });
    if (region) {
      const p = region.properties;
      const terrain = palette.terrain[p.terrain]?.label ?? p.terrain;
      const body = [
        `<b>Terrain:</b> ${terrain}`,
        p.resource && p.resource !== 'null' ? `<b>Produces:</b> ${p.resource}` : '<b>Produces:</b> nothing (the robber lurks here)',
      ].filter(Boolean).join('<br>');
      popup.setLngLat(e.lngLat).setHTML(card(p.name, body, p.terrain)).addTo(map);
    }
  });
}

// True if a .pmtiles file is there and readable (a missing file, or the dev server's
// fallback page, fails the header check).
async function hasArchive(url) {
  try {
    await new PMTiles(url).getHeader();
    return true;
  } catch {
    return false;
  }
}

const FOREST_KIND = { forest: 'Forest', wood: 'Wood', copse: 'Copse' };

function forestCard(p) {
  const pct = Number(p.conifer_pct) || 0;
  const mix = pct >= 60 ? 'Pinewood: pine, fir and spruce'
    : pct >= 25 ? `Mixed woodland, about ${pct}% conifers on the steeper ground`
      : 'Broadleaf: oak, ash and beech';
  const area = Number(p.area_km2);
  const size = area >= 1 ? `${area.toFixed(1)} km²` : `${Math.round(area * 100)} ha`;
  const lines = [
    `<i>${FOREST_KIND[p.kind] ?? 'Woodland'}${has(p.district) ? ` in ${escapeHtml(p.district)}` : ''}</i>`,
    `<b>Size:</b> ${size}`,
    `<b>Trees:</b> ${mix}`,
  ];
  return card(p.name, lines.join('<br>'), 'forest');
}

const TIER_LABEL = {
  capital: 'Capital city', walled_city: 'Walled city', free_town: 'Free town',
  village: 'Village', harbour_village: 'Harbour village',
};
const pretty = (s) => String(s).replace(/_/g, ' ');

function placeCard(p) {
  const prog = JSON.parse(p.programme || '{}');
  const folk = `${pretty(p.faction)} folk`;
  const lines = [
    `<i>${TIER_LABEL[p.tier] ?? pretty(p.tier)} of the ${escapeHtml(folk)} · ${escapeHtml(p.region ?? '')}</i>`,
    `<b>Homes:</b> ${prog.homes}${prog.derelict_homes ? ` (${prog.derelict_homes} empty or ruined)` : ''}`,
    `<b>Market:</b> ${prog.market_stalls} stalls`,
    `<b>Water:</b> ${pretty(p.water)}${p.port && p.port !== 'null' ? ` · <b>Port:</b> ${escapeHtml(p.port)}` : ''}`,
  ];
  if (prog.walls) {
    lines.push(`<b>Defences:</b> ${pretty(prog.walls)}, ${prog.gates} gates · <b>Seat:</b> ${pretty(prog.seat)}`);
    lines.push(`<b>Taverns:</b> ${prog.taverns} · <b>Betting shops:</b> ${prog.betting_shops} · ` +
      `<b>Distilleries:</b> ${prog.distilleries}`);
  }
  lines.push(`<b>Buildings:</b> ${(prog.buildings ?? []).map(pretty).join(', ')}`);
  if (prog.guilds?.length) lines.push(`<b>Guilds:</b> ${prog.guilds.map(escapeHtml).join('; ')}`);
  return card(p.name, lines.join('<br>'), p.kind);
}

const KIND_LABEL = {
  kings_road: "King's road", major_road: 'Major road', minor_road: 'Minor road (lane)',
  mountain_trail: 'Mountain trail', summit_trail: 'Summit trail', lakeside_walk: 'Lakeside walk',
  desert_trail: 'Desert trail', footpath: 'Footpath', river_boat: 'River boat route', lake_ferry: 'Lake ferry',
  bridge: 'Bridge', ford: 'Ford', footbridge: 'Footbridge', stepping_stones: 'Stepping stones',
  ferry_crossing: 'Ferry crossing', river_dock: 'River dock', ferry_landing: 'Ferry landing', summit: 'Summit',
};
const has = (v) => v !== undefined && v !== null && v !== 'null' && v !== '';

function routeCard(f) {
  const p = f.properties;
  const layer = f.layer.id;
  const kind = KIND_LABEL[p.kind] ?? pretty(p.kind ?? p.class);
  const title = has(p.name) ? p.name : `${kind} (unnamed)`;
  const lines = [];
  if (layer === 'crossings') {
    lines.push(`<i>${kind} on a ${pretty(p.route_class)}</i>`, `Over a river draining ${p.river_catchment_km2} km²`);
  } else if (layer === 'stops') {
    lines.push(`<i>${kind}</i>`);
    if (has(p.town)) lines.push(`<b>Serves:</b> ${escapeHtml(p.town)}`);
    if (has(p.elevation_m)) lines.push(`<b>Height:</b> ${p.elevation_m} m`);
  } else if (layer.startsWith('waterways')) {
    lines.push(`<i>${kind}</i>`);
    if (has(p.from_name)) lines.push(`${escapeHtml(p.from_name)} → ${escapeHtml(p.to_name)}`);
    lines.push(`<b>Length:</b> ${p.length_km} km`);
  } else {
    const ends = `${has(p.from_name) ? escapeHtml(p.from_name) : 'junction'} → ${has(p.to_name) ? escapeHtml(p.to_name) : 'junction'}`;
    lines.push(`<i>${kind}</i>`, ends,
      `<b>Length:</b> ${p.length_km} km · <b>Climb:</b> ${p.ascent_m} m up, ${p.descent_m} m down`,
      `<b>Highest point:</b> ${p.highest_m} m · <b>Steepest:</b> ${p.max_grade_pct}%`);
  }
  return card(title, lines.join('<br>'), 'route');
}

const card = (title, body, kind) =>
  `<div class="card card--${kind}"><h3>${escapeHtml(title)}</h3><p>${body}</p></div>`;

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

init().catch((err) => {
  console.error(err);
  document.getElementById('error').textContent = err.message;
  document.getElementById('error').hidden = false;
});
