// Builds the MapLibre style from config/palette.json.
// Each layer's `minzoom` here controls *drawing*; the tippecanoe hints in the
// data control what's *in the tiles*. See docs in README → "How zoom works".

const FONT_REGULAR = ['Noto Sans Regular'];
const FONT_ITALIC = ['Noto Sans Italic'];
const FONT_BOLD = ['Noto Sans Medium'];

// Free, open glyphs. Swap for self-hosted handwritten fonts later (web/public/fonts).
const GLYPHS = 'https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf';

const z = (...stops) => ['interpolate', ['linear'], ['zoom'], ...stops];

function terrainColour(palette, key) {
  const pairs = Object.entries(palette.terrain).flatMap(([t, v]) => [t, v[key]]);
  return ['match', ['get', 'terrain'], ...pairs, '#ff00ff'];
}

export function buildStyle(palette, tilesUrl) {
  const hexFill = [
    'match', ['get', 'zone'],
    'land', terrainColour(palette, 'fill'),
    'sea', palette.water.sea,
    'deep_sea', palette.water.deep_sea,
    'world_edge', palette.world_edge.fill,
    '#ff00ff',
  ];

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
    },
    layers: [
      { id: 'background', type: 'background', paint: { 'background-color': palette.background } },

      // --- base board -------------------------------------------------------
      {
        id: 'hex-fill', type: 'fill', source: 'world', 'source-layer': 'hexes',
        paint: { 'fill-color': hexFill },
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
        id: 'coast-bands', type: 'line', source: 'world', 'source-layer': 'coast_bands',
        minzoom: 7,
        paint: {
          'line-color': palette.water.coast_band,
          'line-width': z(7, 0.5, 12, 2),
          'line-opacity': ['match', ['get', 'band'], 0, 0.55, 1, 0.35, 0.18],
        },
      },
      {
        id: 'hex-grid', type: 'line', source: 'world', 'source-layer': 'hexes',
        filter: ['!=', ['get', 'zone'], 'world_edge'],
        paint: {
          'line-color': ['match', ['get', 'zone'], 'land', terrainColour(palette, 'outline'), palette.hex_grid],
          'line-width': z(5, 0.3, 10, 1.2, 14, 2.5),
          'line-opacity': ['match', ['get', 'zone'], 'land', 0.9, 0.15],
        },
      },
      {
        id: 'coastline', type: 'line', source: 'world', 'source-layer': 'land',
        paint: { 'line-color': palette.coastline, 'line-width': z(5, 1, 10, 3, 14, 5) },
      },
      {
        id: 'hex-hover', type: 'line', source: 'world', 'source-layer': 'hexes',
        filter: ['==', ['get', 'zone'], 'land'],
        paint: {
          'line-color': palette.highlight,
          'line-width': z(6, 2, 12, 5),
          'line-opacity': ['case', ['boolean', ['feature-state', 'hover'], false], 1, 0],
        },
      },

      // --- ports ------------------------------------------------------------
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

      // --- number tokens ------------------------------------------------------
      {
        id: 'tokens-circle', type: 'circle', source: 'world', 'source-layer': 'tokens',
        minzoom: 9,
        paint: {
          'circle-color': palette.token.fill,
          'circle-stroke-color': palette.token.stroke,
          'circle-stroke-width': 1.5,
          'circle-radius': z(9, 9, 12, 22, 14, 40),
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
          'text-size': z(9, 11, 12, 22, 14, 40),
          'text-line-height': 0.9,
          'text-allow-overlap': true,
        },
        paint: {
          'text-color': ['case', ['get', 'hot'], palette.token.hot_text, palette.token.text],
        },
      },

      // --- labels ---------------------------------------------------------------
      {
        id: 'labels-region', type: 'symbol', source: 'world', 'source-layer': 'labels',
        minzoom: 9,
        filter: ['==', ['get', 'kind'], 'region'],
        layout: {
          'text-field': ['get', 'name'],
          'text-font': FONT_ITALIC,
          'text-size': z(9, 10, 12, 16, 14, 22),
          'text-max-width': 8,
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
