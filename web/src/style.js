// Builds the MapLibre style from config/palette.json.
// Each layer's `minzoom` here controls *drawing*; the tippecanoe hints in the
// data control what's *in the tiles*. See README → "How zoom works".

const FONT_REGULAR = ['Noto Sans Regular'];
const FONT_ITALIC = ['Noto Sans Italic'];
const FONT_BOLD = ['Noto Sans Medium'];

// Free, open glyphs. Swap for self-hosted handwritten fonts later (web/public/fonts).
const GLYPHS = 'https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf';

const z = (...stops) => ['interpolate', ['linear'], ['zoom'], ...stops];
const TRANSPARENT = 'rgba(0,0,0,0)';

function terrainColour(palette, key) {
  const pairs = Object.entries(palette.terrain).flatMap(([t, v]) => [t, v[key]]);
  return ['match', ['get', 'terrain'], ...pairs, '#ff00ff'];
}

export function buildStyle(palette, tilesUrl, {
  reliefDetail = false, coastDetail = false, canopy = false, forests = false, landcover = false, pasture = false,
  farmland = false, farm = false, water = false, brick = false, brickworks = false,
} = {}) {
  const relief = palette.relief.stops.flatMap(([h, c]) => [h, c]);

  const style = {
    version: 8,
    name: 'Hex World Atlas',
    glyphs: GLYPHS,
    sources: {
      world: {
        type: 'vector',
        url: `pmtiles://${tilesUrl('world')}`,
        promoteId: 'id', // lets us use feature-state (hover highlight) with our own ids
      },
      relief: {
        // Pre-rendered shaded relief (pipeline/render_relief.py): palette colours, biome
        // tints, hillshade and curvature, TerraTexture-style.
        type: 'raster',
        url: `pmtiles://${tilesUrl('relief')}`,
        tileSize: 256,
      },
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': palette.background } },

      // --- shaded relief (pre-rendered image pyramid) -----------------------------
      {
        id: 'relief', type: 'raster', source: 'relief',
        paint: { 'raster-resampling': 'linear', 'raster-fade-duration': 150 },
      },
      {
        // Invisible, but lets the map know which region you're over (hover, click, music).
        // The biome colours themselves are built into the relief images.
        id: 'regions-fill', type: 'fill', source: 'world', 'source-layer': 'regions',
        paint: { 'fill-color': '#000000', 'fill-opacity': 0 },
      },

      // --- sea ----------------------------------------------------------------------
      {
        id: 'bathymetry', type: 'line', source: 'world', 'source-layer': 'bathymetry',
        paint: {
          'line-color': palette.water.bathymetry,
          'line-width': z(8, 0.5, 13, 1.2),
          'line-opacity': ['match', ['get', 'depth'], 10, 0.35, 50, 0.22, 0.12],
          'line-dasharray': [4, 3],
        },
      },
      {
        id: 'coast-bands', type: 'line', source: 'world', 'source-layer': 'coast_bands',
        paint: {
          'line-color': palette.water.coast_band,
          'line-width': z(7, 0.5, 12, 1.5),
          'line-opacity': ['match', ['get', 'band'], 0, 0.5, 1, 0.3, 0.15],
        },
      },

      // --- rivers and lakes ------------------------------------------------------------
      {
        id: 'lakes', type: 'fill', source: 'world', 'source-layer': 'lakes',
        paint: { 'fill-color': palette.water.lake, 'fill-outline-color': palette.water.river },
      },
      {
        id: 'rivers', type: 'line', source: 'world', 'source-layer': 'rivers',
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': palette.water.river,
          // Width grows with river order (Strahler) and with zoom.
          'line-width': z(7, ['*', 0.25, ['get', 'order']], 12, ['*', 0.9, ['get', 'order']], 15,
            ['*', 2.2, ['get', 'order']]),
          'line-opacity': 0.9,
        },
      },

      // --- contours -----------------------------------------------------------------
      {
        id: 'contours', type: 'line', source: 'world', 'source-layer': 'contours',
        paint: {
          'line-color': ['case', ['get', 'index'], palette.contour.index, palette.contour.line],
          // Zoom must be the outer expression; the index/normal choice goes inside each stop.
          'line-width': z(10, ['case', ['get', 'index'], 0.6, 0.3], 14, ['case', ['get', 'index'], 1.4, 0.8]),
          'line-opacity': ['case', ['get', 'index'], 0.55, 0.35],
        },
      },
      {
        id: 'contour-labels', type: 'symbol', source: 'world', 'source-layer': 'contours',
        minzoom: 12,
        filter: ['get', 'index'],
        layout: {
          'symbol-placement': 'line',
          'text-field': ['concat', ['to-string', ['get', 'elevation']], ' m'],
          'text-font': FONT_REGULAR,
          'text-size': 10,
          'symbol-spacing': 350,
        },
        paint: {
          'text-color': palette.contour.label,
          'text-halo-color': 'rgba(255,250,240,0.7)',
          'text-halo-width': 1.2,
        },
      },

      // --- coast, regions, board ---------------------------------------------------
      {
        id: 'coastline', type: 'line', source: 'world', 'source-layer': 'land',
        paint: { 'line-color': palette.coastline, 'line-width': z(5, 0.8, 10, 1.8, 14, 3) },
      },
      {
        // Borders between regions only (not along the coast, which has its own line).
        id: 'region-borders', type: 'line', source: 'world', 'source-layer': 'region_borders',
        minzoom: 8,
        paint: {
          'line-color': palette.region.border,
          'line-width': z(8, 0.6, 12, 1.5),
          'line-opacity': 0.45,
          'line-dasharray': [3, 2],
        },
      },
      {
        // The original hex board: only its world-edge fill is drawn. The board itself is
        // no longer shown, but its data is still used by the music picker (sea / edge zones).
        id: 'hex-fill', type: 'fill', source: 'world', 'source-layer': 'hexes',
        paint: {
          'fill-color': ['match', ['get', 'zone'], 'world_edge', palette.world_edge.fill, TRANSPARENT],
        },
      },
      {
        id: 'world-edge-glow', type: 'line', source: 'world', 'source-layer': 'world_edge',
        paint: {
          'line-color': palette.world_edge.outline,
          'line-width': z(5, 1, 10, 3),
          'line-dasharray': [2, 2],
          'line-opacity': 0.7,
        },
      },
      {
        id: 'region-hover', type: 'line', source: 'world', 'source-layer': 'regions',
        paint: {
          'line-color': palette.highlight,
          'line-width': z(6, 2, 12, 4),
          'line-opacity': ['case', ['boolean', ['feature-state', 'hover'], false], 0.9, 0],
        },
      },

      // --- transport hierarchy ----------------------------------------------------------------
      // Tier 5: water transport (under the roads)
      {
        id: 'waterways-sea', type: 'line', source: 'world', 'source-layer': 'waterways',
        filter: ['==', ['get', 'kind'], 'sea_lane'],
        paint: {
          'line-color': palette.transport.sea_lane,
          'line-width': z(8, 1, 12, 2, 15, 3),
          'line-dasharray': [4, 3],
          'line-opacity': 0.85,
        },
      },
      {
        id: 'waterways-boat', type: 'line', source: 'world', 'source-layer': 'waterways',
        filter: ['==', ['get', 'kind'], 'river_boat'],
        layout: { 'line-cap': 'round' },
        paint: { 'line-color': palette.transport.water, 'line-width': z(9, 1, 14, 2.5), 'line-dasharray': [0.5, 2.5] },
      },
      {
        id: 'waterways-ferry', type: 'line', source: 'world', 'source-layer': 'waterways',
        filter: ['==', ['get', 'kind'], 'lake_ferry'],
        paint: { 'line-color': palette.transport.water, 'line-width': z(10, 1.2, 14, 2.5), 'line-dasharray': [3, 2] },
      },
      // Tier 4: paths (dashed; trails darker, walks lighter, desert tracks dotted)
      {
        id: 'paths-trail', type: 'line', source: 'world', 'source-layer': 'roads',
        filter: ['all', ['==', ['get', 'class'], 'path'],
          ['match', ['get', 'kind'], ['mountain_trail', 'summit_trail'], true, false]],
        paint: { 'line-color': palette.transport.trail, 'line-width': z(12, 1, 15, 2), 'line-dasharray': [3, 2] },
      },
      {
        id: 'paths-desert', type: 'line', source: 'world', 'source-layer': 'roads',
        filter: ['all', ['==', ['get', 'class'], 'path'], ['==', ['get', 'kind'], 'desert_trail']],
        layout: { 'line-cap': 'round' },
        paint: { 'line-color': palette.transport.desert, 'line-width': z(12, 1.4, 15, 2.6), 'line-dasharray': [0.3, 2] },
      },
      {
        id: 'paths-walk', type: 'line', source: 'world', 'source-layer': 'roads',
        filter: ['all', ['==', ['get', 'class'], 'path'],
          ['match', ['get', 'kind'], ['lakeside_walk', 'footpath'], true, false]],
        paint: { 'line-color': palette.transport.walk, 'line-width': z(12, 0.8, 15, 1.6), 'line-dasharray': [2, 2] },
      },
      // Tiers 1-3: roads (casing under king's and major roads)
      {
        id: 'roads-casing', type: 'line', source: 'world', 'source-layer': 'roads',
        filter: ['match', ['get', 'class'], ['kings_road', 'major_road'], true, false],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': palette.road.casing,
          'line-width': z(6, ['match', ['get', 'class'], 'kings_road', 1.6, 0], 10,
            ['match', ['get', 'class'], 'kings_road', 3.6, 2.2], 14, ['match', ['get', 'class'], 'kings_road', 8, 5]),
          'line-opacity': 0.85,
        },
      },
      {
        id: 'roads', type: 'line', source: 'world', 'source-layer': 'roads',
        filter: ['match', ['get', 'class'], ['kings_road', 'major_road', 'minor_road'], true, false],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: {
          'line-color': ['match', ['get', 'class'], 'kings_road', palette.road.kings, 'major_road', palette.road.high,
            palette.transport.minor],
          'line-width': z(6, ['match', ['get', 'class'], 'kings_road', 0.8, 0], 10,
            ['match', ['get', 'class'], 'kings_road', 2, 'major_road', 1.1, 0.6], 14,
            ['match', ['get', 'class'], 'kings_road', 5, 'major_road', 3, 1.6]),
        },
      },
      // Crossings and stops
      {
        id: 'crossings', type: 'circle', source: 'world', 'source-layer': 'crossings',
        paint: {
          'circle-color': ['match', ['get', 'kind'], 'bridge', palette.road.bridge, 'ferry_crossing',
            palette.transport.water, 'footbridge', palette.transport.trail, palette.water.river],
          'circle-stroke-color': palette.road.casing,
          'circle-stroke-width': 1.2,
          'circle-radius': z(11, ['match', ['get', 'kind'], 'bridge', 3, 2.2], 14, ['match', ['get', 'kind'], 'bridge', 5.5, 4]),
        },
      },
      {
        id: 'stops', type: 'circle', source: 'world', 'source-layer': 'stops',
        paint: {
          'circle-color': ['match', ['get', 'kind'], 'summit', palette.transport.trail, palette.transport.water],
          'circle-stroke-color': palette.road.casing,
          'circle-stroke-width': 1.5,
          'circle-radius': z(11, 3.5, 14, 6),
        },
      },
      {
        id: 'stops-label', type: 'symbol', source: 'world', 'source-layer': 'stops',
        minzoom: 12,
        layout: {
          'text-field': ['match', ['get', 'kind'], 'summit', ['concat', ['to-string', ['get', 'elevation_m']], ' m'],
            'river_dock', 'Dock', 'ferry_landing', 'Ferry', ''],
          'text-font': FONT_ITALIC,
          'text-size': 11,
          'text-offset': [0, 1],
          'text-anchor': 'top',
        },
        paint: { 'text-color': palette.settlement.ink, 'text-halo-color': palette.label.halo, 'text-halo-width': 1.5 },
      },

      // --- settlements and cities ------------------------------------------------------
      {
        id: 'footprints', type: 'line', source: 'world', 'source-layer': 'footprints',
        minzoom: 12,
        paint: {
          'line-color': palette.settlement.ink,
          'line-width': z(12, 1, 15, 2),
          'line-dasharray': [2, 2],
          'line-opacity': 0.6,
        },
      },
      {
        // Settlements: a flat hexagon in the faction's terrain colour (markers.js).
        id: 'settlements-hex', type: 'symbol', source: 'world', 'source-layer': 'settlements',
        filter: ['==', ['get', 'kind'], 'settlement'],
        layout: {
          'icon-image': ['concat', 'hex-town-', ['get', 'faction']],
          'icon-size': z(9, 0.6, 12, 0.9, 15, 1.15),
          'icon-allow-overlap': true,
          'icon-ignore-placement': true,
        },
      },
      {
        // Cities: a raised hexagon, like a game piece on the board; the capital has a gold rim.
        id: 'cities-hex', type: 'symbol', source: 'world', 'source-layer': 'settlements',
        filter: ['==', ['get', 'kind'], 'city'],
        layout: {
          'icon-image': ['concat', ['match', ['get', 'tier'], 'capital', 'hex-capital-', 'hex-city-'],
            ['get', 'faction']],
          'icon-size': z(6, 0.6, 9, 0.8, 12, 1.0, 15, 1.25),
          'icon-allow-overlap': true,
          'icon-ignore-placement': true,
        },
      },
      {
        id: 'cities-label', type: 'symbol', source: 'world', 'source-layer': 'settlements',
        filter: ['==', ['get', 'kind'], 'city'],
        layout: {
          'text-field': ['upcase', ['get', 'name']],
          'text-font': FONT_BOLD,
          'text-size': z(6, ['match', ['get', 'tier'], 'capital', 12, 10], 12,
            ['match', ['get', 'tier'], 'capital', 20, 16]),
          'text-letter-spacing': 0.08,
          'text-offset': [0, 1.5],
          'text-anchor': 'top',
          'symbol-sort-key': ['get', 'rank'],
        },
        paint: {
          'text-color': palette.settlement.city,
          'text-halo-color': palette.label.halo,
          'text-halo-width': 2,
        },
      },
      {
        id: 'settlements-label', type: 'symbol', source: 'world', 'source-layer': 'settlements',
        minzoom: 10,
        filter: ['==', ['get', 'kind'], 'settlement'],
        layout: {
          'text-field': ['get', 'name'],
          'text-font': FONT_REGULAR,
          'text-size': z(10, 10, 14, 14),
          'text-offset': [0, 1.0],
          'text-anchor': 'top',
          'symbol-sort-key': ['get', 'rank'],
        },
        paint: {
          'text-color': palette.settlement.ink,
          'text-halo-color': palette.label.halo,
          'text-halo-width': 1.5,
        },
      },

      // --- ports ------------------------------------------------------------------
      {
        id: 'ports-circle', type: 'circle', source: 'world', 'source-layer': 'ports',
        minzoom: 9,
        paint: {
          'circle-color': ['match', ['get', 'kind'], 'trade_port', palette.port.fill, palette.port.harbour],
          'circle-stroke-color': palette.port.stroke,
          'circle-stroke-width': 1.5,
          'circle-radius': z(9, ['match', ['get', 'kind'], 'trade_port', 5, 4], 13,
            ['match', ['get', 'kind'], 'trade_port', 12, 9]),
        },
      },
      {
        id: 'ports-label', type: 'symbol', source: 'world', 'source-layer': 'ports',
        minzoom: 9,
        layout: {
          'text-field': ['get', 'label'],
          'text-font': FONT_BOLD,
          'text-size': z(9, 10, 13, 15),
          'text-offset': [0, 1.4],
          'text-anchor': 'top',
        },
        paint: {
          'text-color': palette.port.text,
          'text-halo-color': palette.label.halo,
          'text-halo-width': 1.5,
        },
      },

      // --- labels -------------------------------------------------------------------
      {
        id: 'labels-region', type: 'symbol', source: 'world', 'source-layer': 'labels',
        minzoom: 9,
        filter: ['==', ['get', 'kind'], 'region'],
        layout: {
          'text-field': ['get', 'name'],
          'text-font': FONT_ITALIC,
          'text-size': z(9, 10, 12, 15, 14, 20),
          'text-max-width': 8,
          // At the region's centre (where the number token used to sit).
          'text-anchor': 'center',
          'symbol-sort-key': ['get', 'rank'],
        },
        paint: {
          'text-color': palette.label.text,
          'text-halo-color': palette.label.halo,
          'text-halo-width': 1.5,
        },
      },
      {
        id: 'labels-sea', type: 'symbol', source: 'world', 'source-layer': 'labels',
        filter: ['==', ['get', 'kind'], 'sea'],
        layout: {
          'text-field': ['get', 'name'],
          'text-font': FONT_ITALIC,
          'text-size': z(6, 11, 10, 20),
          'text-letter-spacing': 0.2,
        },
        paint: { 'text-color': palette.label.sea_text, 'text-opacity': 0.8 },
      },
      {
        id: 'labels-world-edge', type: 'symbol', source: 'world', 'source-layer': 'labels',
        filter: ['==', ['get', 'kind'], 'world_edge'],
        layout: {
          'text-field': ['upcase', ['get', 'name']],
          'text-font': FONT_REGULAR,
          'text-size': z(6, 10, 10, 18),
          'text-letter-spacing': 0.5,
          'text-rotate': ['get', 'rotate'],
          'text-rotation-alignment': 'map',
          'text-max-width': 40,
        },
        paint: { 'text-color': palette.world_edge.outline, 'text-opacity': 0.8 },
      },
      {
        id: 'labels-island', type: 'symbol', source: 'world', 'source-layer': 'labels',
        maxzoom: 9.5, // the island name fades out once region names take over
        filter: ['==', ['get', 'kind'], 'island'],
        layout: {
          'text-field': ['upcase', ['get', 'name']],
          'text-font': FONT_BOLD,
          'text-size': z(5, 14, 9, 30),
          'text-letter-spacing': 0.3,
        },
        paint: {
          'text-color': palette.label.text,
          'text-halo-color': palette.label.halo,
          'text-halo-width': 2,
          'text-opacity': z(8.5, 1, 9.5, 0),
        },
      },
    ],
  };

  if (reliefDetail) {
    // Close-up relief from the 5 m height map (pipeline/render_relief_detail.py): land
    // and the coastal strip only, from z13. Where it has no tiles (open sea), the 50 m
    // relief underneath shows through.
    style.sources['relief-detail'] = { type: 'raster', url: `pmtiles://${tilesUrl('relief5')}`, tileSize: 256 };
    const at = style.layers.findIndex((l) => l.id === 'relief') + 1;
    style.layers.splice(at, 0, {
      id: 'relief-detail', type: 'raster', source: 'relief-detail', minzoom: 13,
      paint: { 'raster-resampling': 'linear', 'raster-fade-duration': 150 },
    });
  }

  if (landcover) {
    // Fell land cover in the pasture districts (pipeline/render_landcover.py): a quiet
    // tint whose contrast rises with zoom, with textures and sheep close in.
    style.sources.landcover = { type: 'raster', url: `pmtiles://${tilesUrl('landcover')}`, tileSize: 256 };
    const after = style.layers.findIndex((l) => l.id === (reliefDetail ? 'relief-detail' : 'relief')) + 1;
    style.layers.splice(after, 0, {
      id: 'pasture-cover', type: 'raster', source: 'landcover',
      paint: { 'raster-resampling': 'linear', 'raster-fade-duration': 150 },
    });
  }

  if (water) {
    // Lakes and rivers at 1 m with depth bands (pipeline/build_water_hd.py): shaded like the
    // sea, from a pale shallow shelf to deeper blue, but lighter and more gradual. They take
    // over from the 50 m lakes; river lines fade out as the river shapes come in (z14-15.5).
    style.sources.water = { type: 'vector', url: `pmtiles://${tilesUrl('water')}` };
    const lakes = style.layers.findIndex((l) => l.id === 'lakes');
    style.layers[lakes].layout = { visibility: 'none' };
    const rivers = style.layers.find((l) => l.id === 'rivers');
    rivers.paint['line-opacity'] = z(13.5, 0.9, 15.5, 0);
    style.layers.splice(lakes + 1, 0,
      {
        id: 'water-depth', type: 'fill', source: 'water', 'source-layer': 'water_depth',
        layout: { 'fill-sort-key': ['get', 'depth_m'] },
        paint: {
          'fill-color': ['interpolate', ['linear'], ['get', 'depth_m'],
            0, '#a8d3e5', 1, '#97c9e0', 2.5, '#84bdd9', 5, '#72b0d0', 10, '#62a2c6', 18, '#5594bb', 30, '#4a88b0'],
          'fill-antialias': true,
        },
      },
      {
        id: 'lake-shore', type: 'line', source: 'water', 'source-layer': 'lakes',
        paint: { 'line-color': palette.water.river, 'line-width': z(10, 0.4, 16, 1.1), 'line-opacity': 0.8 },
      },
      {
        id: 'river-banks', type: 'line', source: 'water', 'source-layer': 'rivers', minzoom: 14,
        paint: { 'line-color': palette.water.river, 'line-width': z(14, 0.3, 16, 0.8), 'line-opacity': 0.7 },
      },
    );
  }

  if (brick) {
    // Brick country in the hills districts (pipeline/render_brick.py): a light rose-brown wash
    // of heath, gorse and grass, with sandstone tors, quarries, spoil, clay pits and flooded pits.
    style.sources.brick = { type: 'raster', url: `pmtiles://${tilesUrl('brick')}`, tileSize: 256 };
    const after = style.layers.findIndex((l) => l.id === (reliefDetail ? 'relief-detail' : 'relief')) + 1;
    style.layers.splice(after, 0, {
      id: 'brick-cover', type: 'raster', source: 'brick',
      paint: { 'raster-resampling': 'linear', 'raster-fade-duration': 150 },
    });
  }

  if (brickworks) {
    // Kilns, drying sheds, chimneys, quarry tracks and kiln smoke (pipeline/build_brick.py), under the roads.
    style.sources.brickworks = { type: 'vector', url: `pmtiles://${tilesUrl('brickworks')}` };
    const at = style.layers.findIndex((l) => l.id === 'waterways-sea');
    const kind = (k) => ['==', ['get', 'kind'], k];
    style.layers.splice(at, 0,
      {
        id: 'quarry-tracks', type: 'line', source: 'brickworks', 'source-layer': 'tracks',
        filter: ['in', ['get', 'kind'], ['literal', ['quarry_track', 'pit_track']]],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': '#8a6a45', 'line-width': z(13, 0.6, 16, 2), 'line-dasharray': [2, 1.5] },
      },
      {
        id: 'pit-footpaths', type: 'line', source: 'brickworks', 'source-layer': 'tracks', filter: kind('footpath'),
        layout: { 'line-cap': 'round' },
        paint: { 'line-color': '#7a6a55', 'line-width': z(14, 0.6, 16, 1.4), 'line-dasharray': [1, 2] },
      },
      {
        id: 'brickworks-drives', type: 'line', source: 'brickworks', 'source-layer': 'tracks', filter: kind('drive'),
        layout: { 'line-cap': 'butt' },
        paint: { 'line-color': '#b39c80', 'line-width': z(13, 1, 16, 5) },
      },
      {
        id: 'brickworks-shadow', type: 'fill', source: 'brickworks', 'source-layer': 'buildings',
        filter: ['in', ['get', 'kind'], ['literal', ['kiln', 'drying_shed', 'chimney', 'warehouse', 'quarry_office',
          'cutting_shed', 'store', 'crane_base', 'pit_house', 'engine_house']]],
        paint: { 'fill-color': '#1e1a14', 'fill-opacity': 0.3, 'fill-translate': [1.5, 1.5] },
      },
      {
        id: 'site-buildings', type: 'fill', source: 'brickworks', 'source-layer': 'buildings',
        filter: ['in', ['get', 'kind'], ['literal', ['quarry_office', 'cutting_shed', 'store', 'crane_base', 'pit_house', 'engine_house']]],
        paint: { 'fill-color': '#8c7f6c', 'fill-outline-color': '#3a342c' },
      },
      {
        id: 'site-ruins', type: 'fill', source: 'brickworks', 'source-layer': 'buildings', filter: kind('ruin'),
        paint: { 'fill-color': '#7d7262', 'fill-opacity': 0.55, 'fill-outline-color': '#3a342c' },
      },
      {
        id: 'brickworks-warehouses', type: 'fill', source: 'brickworks', 'source-layer': 'buildings', filter: kind('warehouse'),
        paint: { 'fill-color': '#857f76', 'fill-outline-color': '#4a463f' },
      },
      {
        id: 'brickworks-sheds', type: 'fill', source: 'brickworks', 'source-layer': 'buildings', filter: kind('drying_shed'),
        paint: { 'fill-color': '#9c4a32', 'fill-outline-color': '#5a2a1c' },
      },
      {
        id: 'brickworks-kilns', type: 'fill', source: 'brickworks', 'source-layer': 'buildings', filter: kind('kiln'),
        paint: { 'fill-color': '#7a3a28', 'fill-outline-color': '#3b2a1a' },
      },
      {
        id: 'brickworks-kiln-mouths', type: 'fill', source: 'brickworks', 'source-layer': 'buildings', filter: kind('kiln_mouth'),
        paint: { 'fill-color': '#2b1d14' },
      },
      {
        id: 'brickworks-chimneys', type: 'fill', source: 'brickworks', 'source-layer': 'buildings', filter: kind('chimney'),
        paint: { 'fill-color': '#5a3a2a', 'fill-outline-color': '#2b1d14' },
      },
      {
        id: 'kiln-smoke', type: 'symbol', source: 'brickworks', 'source-layer': 'smoke', minzoom: 15,
        layout: { 'icon-image': 'smoke', 'icon-size': z(15, 0.6, 17, 1.3), 'icon-allow-overlap': true,
          'icon-anchor': 'bottom-left' },
        paint: { 'icon-opacity': z(15, 0.5, 16, 0.85) },
      },
      {
        id: 'brickworks-units', type: 'symbol', source: 'brickworks', 'source-layer': 'units', minzoom: 14,
        layout: {
          'text-field': ['get', 'name'], 'text-font': FONT_REGULAR, 'text-size': z(14, 9, 16, 12),
          'text-max-width': 7, 'text-padding': 2,
        },
        paint: { 'text-color': '#5a2a1c', 'text-halo-color': 'rgba(243, 231, 201, 0.85)', 'text-halo-width': 1.2 },
      },
    );
  }

  if (farmland) {
    // Wheat country in the fields districts (pipeline/render_farmland.py): the patchwork of
    // grain, green crop and plough, floodplain meadows and outcrops.
    style.sources.farmland = { type: 'raster', url: `pmtiles://${tilesUrl('farmland')}`, tileSize: 256 };
    const below = landcover ? 'pasture-cover' : reliefDetail ? 'relief-detail' : 'relief';
    const after = style.layers.findIndex((l) => l.id === below) + 1;
    style.layers.splice(after, 0, {
      id: 'farm-cover', type: 'raster', source: 'farmland',
      paint: { 'raster-resampling': 'linear', 'raster-fade-duration': 150 },
    });
  }

  if (farm) {
    // Hedgerows, dry stone walls, hedgerow trees and thatched farmsteads (pipeline/build_farmland.py),
    // under the roads.
    style.sources.farm = { type: 'vector', url: `pmtiles://${tilesUrl('farm')}` };
    const at = style.layers.findIndex((l) => l.id === 'waterways-sea');
    style.layers.splice(at, 0,
      {
        id: 'farm-walls', type: 'line', source: 'farm', 'source-layer': 'boundaries',
        filter: ['==', ['get', 'kind'], 'wall'],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: { 'line-color': '#6b665d', 'line-width': z(13, 0.4, 16, 1.6), 'line-opacity': z(13, 0.5, 15, 0.9) },
      },
      {
        id: 'farm-hedges', type: 'line', source: 'farm', 'source-layer': 'boundaries',
        filter: ['==', ['get', 'kind'], 'hedge'],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: { 'line-color': '#3f5a2c', 'line-width': z(13, 0.6, 16, 3.4), 'line-opacity': z(13, 0.55, 15, 0.95) },
      },
      {
        id: 'farm-trees-shadow', type: 'fill', source: 'farm', 'source-layer': 'trees',
        paint: { 'fill-color': '#1e2a14', 'fill-opacity': 0.3, 'fill-translate': [1.5, 1.5] },
      },
      {
        id: 'farm-trees', type: 'fill', source: 'farm', 'source-layer': 'trees',
        paint: { 'fill-color': '#35512a', 'fill-outline-color': '#26391d' },
      },
      {
        id: 'farm-scarecrows', type: 'symbol', source: 'farm', 'source-layer': 'scarecrows', minzoom: 15,
        layout: { 'icon-image': 'scarecrow', 'icon-size': z(15, 0.7, 17, 1.2), 'icon-allow-overlap': true },
      },
      {
        id: 'farm-buildings-shadow', type: 'fill', source: 'farm', 'source-layer': 'buildings',
        paint: { 'fill-color': '#1e1a14', 'fill-opacity': 0.28, 'fill-translate': [1.5, 1.5] },
      },
      {
        id: 'farm-buildings', type: 'fill', source: 'farm', 'source-layer': 'buildings',
        paint: { 'fill-color': '#c9a865', 'fill-outline-color': '#6e5130' },
      },
    );
  }

  if (pasture) {
    // Dry stone walls, field barns, shepherds' huts and sheepfolds (pipeline/build_pasture.py),
    // under the roads so walled lanes read as lanes.
    style.sources.pasture = { type: 'vector', url: `pmtiles://${tilesUrl('pasture')}` };
    const stone = '#6b665d';
    const at = style.layers.findIndex((l) => l.id === 'waterways-sea');
    style.layers.splice(at, 0,
      {
        id: 'walls', type: 'line', source: 'pasture', 'source-layer': 'walls',
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: {
          'line-color': stone,
          'line-width': ['interpolate', ['linear'], ['zoom'],
            13, ['match', ['get', 'kind'], ['fell', 'fellside'], 0.8, 0.5],
            16, ['match', ['get', 'kind'], ['fell', 'fellside'], 2.4, 1.7]],
          'line-opacity': z(13, 0.55, 15, 0.95),
        },
      },
      {
        id: 'buildings-shadow', type: 'fill', source: 'pasture', 'source-layer': 'buildings',
        paint: { 'fill-color': '#1e1a14', 'fill-opacity': 0.25, 'fill-translate': [1.5, 1.5] },
      },
      {
        id: 'buildings', type: 'fill', source: 'pasture', 'source-layer': 'buildings',
        paint: { 'fill-color': '#8f8c86', 'fill-outline-color': '#4a463f' },
      },
    );
  }

  if (canopy) {
    // Forest canopy (pipeline/render_forest.py): see-through, satellite-style tree cover,
    // drawn on the relief and under rivers, roads and towns.
    style.sources.canopy = { type: 'raster', url: `pmtiles://${tilesUrl('canopy')}`, tileSize: 256 };
    const below = farmland ? 'farm-cover' : landcover ? 'pasture-cover' : reliefDetail ? 'relief-detail' : 'relief';
    const after = style.layers.findIndex((l) => l.id === below) + 1;
    style.layers.splice(after, 0, {
      id: 'forest-canopy', type: 'raster', source: 'canopy',
      paint: { 'raster-resampling': 'linear', 'raster-fade-duration': 150, 'raster-opacity': z(8, 0.85, 11, 1) },
    });
  }

  if (forests) {
    // Named forests, woods and copses (pipeline/build_forest.py): invisible shapes for
    // hover and click, and their names.
    style.sources.forest = { type: 'vector', url: `pmtiles://${tilesUrl('forest')}` };
    const at = style.layers.findIndex((l) => l.id === 'regions-fill') + 1;
    style.layers.splice(at, 0, {
      id: 'forest-hit', type: 'fill', source: 'forest', 'source-layer': 'forests',
      paint: { 'fill-color': '#000000', 'fill-opacity': 0 },
    });
    const labelsAt = style.layers.findIndex((l) => l.id === 'labels-region');
    style.layers.splice(labelsAt, 0, {
      id: 'forest-labels', type: 'symbol', source: 'forest', 'source-layer': 'forest_labels',
      layout: {
        'text-field': ['get', 'name'],
        'text-font': FONT_ITALIC,
        'text-size': z(9, ['match', ['get', 'kind'], 'forest', 11, 9], 13,
          ['match', ['get', 'kind'], 'forest', 17, 'wood', 11, 10], 16,
          ['match', ['get', 'kind'], 'forest', 20, 'wood', 14, 12]),
        'text-letter-spacing': ['match', ['get', 'kind'], 'forest', 0.12, 0.04],
        'text-max-width': 8,
        'symbol-sort-key': ['-', 0, ['get', 'area_km2']],
      },
      paint: {
        'text-color': '#1f3d1a',
        'text-halo-color': 'rgba(236, 228, 196, 0.85)',
        'text-halo-width': 1.5,
      },
    });
  }

  if (coastDetail) {
    // The 1 m coastline (pipeline/build_coast_hd.py) takes over from the 50 m one at z13,
    // where the close-up relief starts, so the two shores match.
    style.sources.coast = { type: 'vector', url: `pmtiles://${tilesUrl('coast')}` };
    const coast50 = style.layers.find((l) => l.id === 'coastline');
    coast50.maxzoom = 13;
    style.layers.splice(style.layers.indexOf(coast50) + 1, 0, {
      id: 'coastline-hd', type: 'line', source: 'coast', 'source-layer': 'coastline', minzoom: 13,
      paint: { 'line-color': palette.coastline, 'line-width': z(13, 2, 16, 1.2, 18, 1.6) },
    });
  }
  return style;
}
