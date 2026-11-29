import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
// MapLibre v6 runs tile parsing in a separate worker file. `?url` makes Vite copy
// it into the build and gives us its final URL (without this the map stays blank).
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import { Protocol } from 'pmtiles';

import palette from '../../config/palette.json';
import musicConfig from '../../config/music.json';
import { MusicControl, MusicPlayer, pickTrack } from './music.js';
import { buildStyle } from './style.js';
import './app.css';

maplibregl.setWorkerUrl(workerUrl);

// Register pmtiles:// once, so sources can point straight at .pmtiles files.
const protocol = new Protocol();
maplibregl.addProtocol('pmtiles', protocol.tile);

// Resolve relative to the page, so it works locally and under /<repo>/ on GitHub Pages.
const asset = (path) => new URL(path, document.baseURI).href;
const tilesUrl = (name) => asset(`tiles/${name}.pmtiles`);

const params = new URLSearchParams(location.search);
const DEBUG = params.has('debug');

async function init() {
  const meta = await fetch(asset('tiles/meta.json')).then((r) => {
    if (!r.ok) throw new Error('tiles/meta.json not found — run `make tiles` first.');
    return r.json();
  });

  document.getElementById('world-name').textContent = meta.name;

  const [minx, miny, maxx, maxy] = meta.bounds;
   const worldBounds = [[minx, miny], [maxx, maxy]];

  const map = new maplibregl.Map({
    container: 'map',
    style: buildStyle(palette, tilesUrl),
    bounds: worldBounds,
    // Hard limit: the view can never show anything outside the world's edges.
    maxBounds: worldBounds,
    minZoom: meta.minzoom,
    maxZoom: meta.maxzoom,
    renderWorldCopies: false,
    attributionControl: { compact: true, customAttribution: 'A fictional world' },
    hash: true, // URL keeps zoom/position — handy for sharing a spot
  });

    // Hard zoom-out limit: the zoom at which the world exactly fills the screen.
  // Recalculated when the window changes size.
  const lockMinZoom = () => {
    map.setMinZoom(null);
    const fit = map.cameraForBounds(worldBounds, { padding: 0 });
    map.setMinZoom(Math.max(meta.minzoom, fit.zoom));
  };
  lockMinZoom();
  map.on('resize', lockMinZoom);  

  map.addControl(new maplibregl.NavigationControl({ visualizePitch: false }), 'top-right');
  map.addControl(new maplibregl.ScaleControl({ unit: 'metric' }), 'bottom-left');
  map.touchZoomRotate.disableRotation();
  map.dragRotate.disable();
  if (DEBUG) map.showTileBoundaries = true;

  // Zoom readout: useful while tuning which features appear when.
  const zoomEl = document.getElementById('zoom');
  const showZoom = () => (zoomEl.textContent = `z ${map.getZoom().toFixed(1)}`);
  map.on('zoom', showZoom);
  map.on('load', showZoom);

  setupHover(map);
  setupPopups(map);
  setupMusic(map);
  window.map = map; // for poking at in the browser console
}

function setupMusic(map) {
  let control;
  const player = new MusicPlayer(musicConfig, asset, () => control?.render());
  control = new MusicControl(player);
  map.addControl(control, 'top-right');

  // Re-pick the track whenever the view settles (after a pan, zoom or fly-to).
  const update = () => player.play(pickTrack(map, musicConfig));
  map.on('moveend', update);
  map.on('idle', update); // first load, and once new tiles have rendered
}

function setupHover(map) {
  let hovered = null;
  const clear = () => {
    if (hovered !== null) map.setFeatureState({ source: 'world', sourceLayer: 'hexes', id: hovered }, { hover: false });
    hovered = null;
  };
  map.on('mousemove', 'hex-fill', (e) => {
    const f = e.features[0];
    if (f.properties.zone !== 'land') {
      clear();
      map.getCanvas().style.cursor = '';
      return;
    }
    if (hovered !== f.id) {
      clear();
      hovered = f.id;
      map.setFeatureState({ source: 'world', sourceLayer: 'hexes', id: hovered }, { hover: true });
    }
    map.getCanvas().style.cursor = 'pointer';
  });
  map.on('mouseleave', 'hex-fill', () => {
    clear();
    map.getCanvas().style.cursor = '';
  });
}

function setupPopups(map) {
  const popup = new maplibregl.Popup({ maxWidth: '280px', className: 'atlas-popup' });

  map.on('click', (e) => {
    const [port] = map.queryRenderedFeatures(e.point, { layers: ['ports-circle', 'ports-label'] });
    if (port) {
      const p = port.properties;
      const what = p.kind === 'generic' ? 'Trade any 3 goods for 1' : `Trade 2 ${p.kind} for 1 of anything`;
      popup.setLngLat(port.geometry.coordinates).setHTML(card(`${p.ratio} Harbour`, what, 'port')).addTo(map);
      return;
    }
    const [hex] = map.queryRenderedFeatures(e.point, { layers: ['hex-fill'] });
    if (hex && hex.properties.zone === 'land') {
      const p = hex.properties;
      const terrain = palette.terrain[p.terrain]?.label ?? p.terrain;
      const body = [
        `<b>Terrain:</b> ${terrain}`,
        p.resource && p.resource !== 'null' ? `<b>Produces:</b> ${p.resource}` : '<b>Produces:</b> nothing (the robber lurks here)',
        p.number ? `<b>Number:</b> ${p.number}` : '',
      ].filter(Boolean).join('<br>');
      popup.setLngLat(e.lngLat).setHTML(card(p.name, body, p.terrain)).addTo(map);
    }
  });
}

const card = (title, body, kind) =>
  `<div class="card card--${kind}"><h3>${escapeHtml(title)}</h3><p>${body}</p></div>`;

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

init().catch((err) => {
  console.error(err);
  document.getElementById('error').textContent = err.message;
  document.getElementById('error').hidden = false;
});
