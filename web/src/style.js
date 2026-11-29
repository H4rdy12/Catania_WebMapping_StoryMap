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

export function buildStyle(palette, tilesUrl) {
  const relief = palette.relief.stops.flatMap(([h, c]) => [h, c]);

  return {
    version: 8,
    name: 'Hex World Atlas',
    glyphs: GLYPHS,
    sources: {
      world: {
        type: 'vector',
        url: `pmtiles://${tilesUrl('world')}`,
        promoteId: 'id', // lets us use feature-state (hover highlight) with our own ids
      },
      terrain: {
        type: 'raster-dem',
        url: `pmtiles://${tilesUrl('terrain')}`,
        encoding: 'terrarium',
        tileSize: 256,
      },
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': palette.background } },

      // --- relief from the height map --------------------------------------------
      {
        id: 'terrain-relief', type: 'color-relief', source: 'terrain',
        paint: { 'color-relief-color': ['interpolate', ['linear'], ['elevation'], ...relief] },
      },
      {
        // Biome tint over the relief: green woods, golden fields, sandy desert...
        id: 'regions-fill', type: 'fill', source: 'world', 'source-layer': 'regions',
        paint: {
          'fill-color': terrainColour(palette, 'fill'),
          'fill-opacity': ['match', ['get', 'terrain'], 'mountains', 0.05, palette.region.tint_opacity],
        },
      },
      {
        id: 'terrain-hillshade', type: 'hillshade', source: 'terrain',
        paint: {
          'hillshade-shadow-color': palette.hillshade.shadow,
          'hillshade-highlight-color': palette.hillshade.highlight,
          'hillshade-accent-color': palette.hillshade.accent,
          'hillshade-exaggeration': z(6, 0.65, 10, 0.5, 13, 0.35),
        },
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
        id: 'region-borders', type: 'line', source: 'world', 'source-layer': 'regions',
        minzoom: 8,
        paint: {
          'line-color': palette.region.border,
          'line-width': z(8, 0.6, 12, 1.5),
          'line-opacity': 0.45,
          'line-dasharray': [3, 2],
        },
      },
      {
        // The original hex board, as a faint "game board" overlay. Also used for
        // world-edge fill and by the music picker (sea / edge zones).
        id: 'hex-fill', type: 'fill', source: 'world', 'source-layer': 'hexes',
        paint: {
          'fill-color': ['match', ['get', 'zone'], 'world_edge', palette.world_edge.fill, TRANSPARENT],
        },
      },
      {
        id: 'hex-grid', type: 'line', source: 'world', 'source-layer': 'hexes',
        filter: ['!=', ['get', 'zone'], 'world_edge'],
        paint: {
          'line-color': palette.hex_grid,
          'line-width': z(5, 0.3, 10, 0.8, 14, 1.5),
          'line-opacity': z(6, 0.08, 10, 0.04),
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

      // --- ports ------------------------------------------------------------------
      {
        id: 'ports-circle', type: 'circle', source: 'world', 'source-layer': 'ports',
        minzoom: 9,
        paint: {
          'circle-color': palette.port.fill,
          'circle-stroke-color': palette.port.stroke,
          'circle-stroke-width': 1.5,
          'circle-radius': z(9, 5, 13, 12),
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

      // --- number tokens ----------------------------------------------------------
      {
        id: 'tokens-circle', type: 'circle', source: 'world', 'source-layer': 'tokens',
        minzoom: 9,
        paint: {
          'circle-color': palette.token.fill,
          'circle-stroke-color': palette.token.stroke,
          'circle-stroke-width': 1.5,
          'circle-radius': z(9, 9, 12, 18, 14, 26),
          'circle-opacity': 0.92,
        },
      },
      {
        id: 'tokens-number', type: 'symbol', source: 'world', 'source-layer': 'tokens',
        minzoom: 9,
        layout: {
          'text-field': [
            'format',
            ['to-string', ['get', 'number']], {},
            '\n', {},
            ['match', ['get', 'pips'], 1, '•', 2, '••', 3, '•••', 4, '••••', '•••••'], { 'font-scale': 0.6 },
          ],
          'text-font': FONT_BOLD,
          'text-size': z(9, 11, 12, 18, 14, 26),
          'text-line-height': 0.9,
          'text-allow-overlap': true,
        },
        paint: {
          'text-color': ['case', ['get', 'hot'], palette.token.hot_text, palette.token.text],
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
          // Sits just below the token at the same point; grows with the token.
          'text-offset': z(9, ['literal', [0, 1.6]], 12, ['literal', [0, 2.2]], 14, ['literal', [0, 2.4]]),
          'text-anchor': 'top',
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
}
