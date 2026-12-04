/**
 * Catan map furniture for MapLibre GL JS.
 *
 * - The paper sheet (torn parchment edge, ornate hex-rosette border, neatlines,
 *   corner rosettes) is real map geometry, so it pans and zooms with the map
 *   like a sheet of paper.
 * - Sea creatures (mermaid, sea serpent) are hex mosaics, also map geometry,
 *   so zooming in reveals their detail. Click one to show its lore.
 * - Title, compass and scale bar are printed on the paper too: map geometry,
 *   lettering included, so everything pans and zooms together.
 *
 * Usage:
 *   import { addCatanFurniture } from './catan-furniture.js';
 *   map.on('load', () => addCatanFurniture(map, {
 *     maplibregl,                       // the maplibre-gl module / global
 *     sheet: [west, south, east, north] // the world extent in lng/lat
 *   }));
 */

import { GLYPHS } from './catan-glyphs.js';

// ---------------------------------------------------------------------------
// Palette (matches the mockups and the relief palette)
// ---------------------------------------------------------------------------
export const PALETTE = {
  ink: '#3b2a1a',
  parchment: '#ecdcb6',
  parchmentEdge: '#8a6a3e',
  gold: '#e0ac3c',
  red: '#a8361f',
  teal: '#4f8570',
  table: '#2a1e14',
  vignette: '#6f5a38',
  terrain: ['#e3c15a', '#4f7a3a', '#9cc160', '#c0643a', '#8a8a86'],
};

// Where the creatures sit, as fractions of the sheet (0,0 = top-left).
// These are the positions from the v6 mockup. Swap `at` for `lngLat: [lng, lat]`
// to pin a creature to an exact spot.
export const DEFAULT_CREATURES = [
  { id: 'mermaid', at: [0.1385, 0.7442], size: 1,
    lore: '<b>The Mermaid of the Western Reef</b><br>Sailors say she sings before a storm.' },
  { id: 'serpent', at: [0.6685, 0.9234], size: 1, // south-east sea, clear of the key column
    lore: '<b>The Eastern Sea Serpent</b><br>Three humps, never four. Give it a wide berth.' },
];

// ---------------------------------------------------------------------------
// Geometry helpers: work in Web Mercator metres so hexes stay regular.
// ---------------------------------------------------------------------------
const RE = 6378137;
const EQUATOR = 40075016.686;
const S3 = Math.sqrt(3);
const toM = ([lng, lat]) => [
  (RE * lng * Math.PI) / 180,
  RE * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360)),
];
const toLL = ([x, y]) => [
  +((x / RE) * (180 / Math.PI)).toFixed(7),
  +((2 * Math.atan(Math.exp(y / RE)) - Math.PI / 2) * (180 / Math.PI)).toFixed(7),
];

function seeded(seed) {
  let s = seed;
  return () => { s = (s * 16807) % 2147483647; return s / 2147483647; };
}

function hexRing(cx, cy, r) {
  const ring = [];
  for (let i = 0; i < 6; i++) {
    const a = (Math.PI / 180) * (60 * i - 90);
    ring.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
  }
  ring.push(ring[0]);
  return ring;
}

const rectRing = (x0, y0, x1, y1) => [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]];

const circleRing = (cx, cy, r, n = 40) => {
  const ring = [];
  for (let i = 0; i <= n; i++) {
    const a = (i / n) * 2 * Math.PI;
    ring.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
  }
  return ring;
};

class FeatureList {
  constructor() { this.features = []; this.z = 0; }
  /** rings in metres; first ring outer, others holes */
  add(rings, fill, extra = {}) {
    this.features.push({
      type: 'Feature',
      properties: { fill, z: this.z++, ...extra },
      geometry: { type: 'Polygon', coordinates: rings.map((r) => r.map(toLL)) },
    });
  }
  hex(cx, cy, r, fill, extra) { this.add([hexRing(cx, cy, r)], fill, extra); }
  collection() { return { type: 'FeatureCollection', features: this.features }; }
}

/**
 * The sheet in metres plus a design scale `k`.
 * The mockup's sheet was 650 x 430 design px; k = metres per design px.
 */
function sheetFrame(sheet) {
  const [x0, y0] = toM([sheet[0], sheet[1]]);
  const [x1, y1] = toM([sheet[2], sheet[3]]);
  const kx = (x1 - x0) / 650;
  const ky = (y1 - y0) / 430;
  return { x0, y0, x1, y1, kx, ky, k: Math.min(kx, ky) };
}

// ---------------------------------------------------------------------------
// The paper sheet
// ---------------------------------------------------------------------------
export function buildSheetGeoJSON(sheet, { table = true } = {}) {
  const P = PALETTE;
  const { x0, y0, x1, y1, k } = sheetFrame(sheet);
  const rnd = seeded(7);
  const F = new FeatureList();
  const inset = (d) => [x0 + d, y0 + d, x1 - d, y1 - d];
  const frame = (dOuter, dInner, fill, extra) => {
    const a = inset(dOuter), b = inset(dInner);
    F.add([rectRing(...a), rectRing(...b).reverse()], fill, extra);
  };

  // Torn parchment edge, 7 design px outside the border
  const m = 7 * k, j = 1.5 * k;
  const torn = [];
  const edge = (ax, ay, bx, by, n) => {
    for (let i = 0; i < n; i++) {
      const t = i / n;
      torn.push([ax + (bx - ax) * t + (rnd() - 0.5) * 2 * j, ay + (by - ay) * t + (rnd() - 0.5) * 2 * j]);
    }
  };
  edge(x0 - m, y1 + m, x1 + m, y1 + m, 80);
  edge(x1 + m, y1 + m, x1 + m, y0 - m, 55);
  edge(x1 + m, y0 - m, x0 - m, y0 - m, 80);
  edge(x0 - m, y0 - m, x0 - m, y1 + m, 55);
  torn.push(torn[0]);

  // Table beyond the paper (world minus the sheet)
  if (table) {
    const [wx0, wy0] = toM([-179.9, -85]);
    const [wx1, wy1] = toM([179.9, 85]);
    F.add([rectRing(wx0, wy0, wx1, wy1), [...torn].reverse()], P.table);
  }

  // Parchment from the torn edge in to where the map shows (10 design px in)
  const inner = inset(10 * k);
  F.add([torn, rectRing(...inner).reverse()], P.parchment);

  // Darkened inner edge of the paper
  // (nested, overlapping bands so there are no seams between them)
  for (let i = 1; i <= 10; i++) frame(10 * k, (10 + 1.2 * i) * k, P.vignette, { op: 0.01 });

  // Ornate hex band: 6.5 design px wide, rosette pattern (q + 3r) mod 7
  const bandIn = 6.5 * k, r = 1.45 * k, dx = S3 * r, dy = 1.5 * r;
  let row = 0;
  for (let y = y1; y >= y0; y -= dy, row++) {
    let col = 0;
    for (let x = x0 + (row & 1 ? dx / 2 : 0); x <= x1; x += dx, col++) {
      const inside = x > x0 + bandIn && x < x1 - bandIn && y > y0 + bandIn && y < y1 - bandIn;
      if (inside) continue;
      const q = col - (row - (row & 1)) / 2;
      const f = (((q + 3 * row) % 7) + 7) % 7;
      F.hex(x, y, r * 0.9, f === 0 ? P.gold : f === 1 || f === 4 ? P.red : P.ink);
    }
  }

  // Neatlines: outer (1.4 px), inner (0.9 px), dashed rule (1.1 px, 4 on 4 off).
  // Level 1 so they sit cleanly over the band's hex edges.
  const LINE = { top: 1 };
  frame(-0.7 * k, 0.7 * k, P.ink, LINE);
  frame(6.55 * k, 7.45 * k, P.ink, LINE);
  const dI = 9 * k, w = 0.55 * k, dash = 4 * k;
  const [ax0, ay0, ax1, ay1] = inset(dI);
  for (let x = ax0; x < ax1; x += 2 * dash) {
    const xe = Math.min(x + dash, ax1);
    F.add([rectRing(x, ay0 - w, xe, ay0 + w)], P.ink, LINE);
    F.add([rectRing(x, ay1 - w, xe, ay1 + w)], P.ink, LINE);
  }
  for (let y = ay0; y < ay1; y += 2 * dash) {
    const ye = Math.min(y + dash, ay1);
    F.add([rectRing(ax0 - w, y, ax0 + w, ye)], P.ink, LINE);
    F.add([rectRing(ax1 - w, y, ax1 + w, ye)], P.ink, LINE);
  }

  // Corner rosettes
  // Ornaments are tagged `top: 2` and drawn in their own layer above the band
  // and neatlines, so edges underneath never show through them.
  const TOP = { top: 2 };
  const rosette = (cx, cy, rr) => {
    const R = rr * S3 * 3.6;
    F.add([circleRing(cx, cy, R + 0.6 * k)], P.ink, TOP);
    F.add([circleRing(cx, cy, R)], P.parchment, TOP);
    const ring = (n, rad, colour) => {
      for (let i = 0; i < 6 * n; i++) {
        const side = Math.floor(i / n), t = (i % n) / n;
        const a1 = (side * Math.PI) / 3 + Math.PI / 6, a2 = ((side + 1) * Math.PI) / 3 + Math.PI / 6;
        const ax = Math.cos(a1) * rad, ay = Math.sin(a1) * rad;
        const bx = Math.cos(a2) * rad, by = Math.sin(a2) * rad;
        F.hex(cx + ax + (bx - ax) * t, cy + ay + (by - ay) * t, rr * 0.92, colour(i), TOP);
      }
    };
    ring(3, rr * S3 * 3, (i) => (i % 3 === 0 ? P.gold : P.teal));
    ring(2, rr * S3 * 2, () => P.red);
    ring(1, rr * S3, () => P.parchment);
    F.hex(cx, cy, rr * 0.92, P.gold, TOP);
    F.hex(cx, cy, rr * 0.45, P.red, TOP);
  };
  const c = 3 * k, rr = 1.15 * k;
  rosette(x0 + c, y1 - c, rr); rosette(x1 - c, y1 - c, rr);
  rosette(x0 + c, y0 + c, rr); rosette(x1 - c, y0 + c, rr);

  // Small ornaments at the middle of each side
  const midX = (x0 + x1) / 2, midY = (y0 + y1) / 2;
  const miniH = (cx, cy) => {
    F.add([rectRing(cx - 6.5 * k, cy - 4.5 * k, cx + 6.5 * k, cy + 4.5 * k)], P.ink, TOP);
    F.add([rectRing(cx - 6 * k, cy - 4 * k, cx + 6 * k, cy + 4 * k)], P.parchment, TOP);
    F.hex(cx, cy, 2.8 * k, P.gold, TOP);
    F.hex(cx - 4.3 * k, cy, 1.5 * k, P.red, TOP);
    F.hex(cx + 4.3 * k, cy, 1.5 * k, P.red, TOP);
    F.hex(cx, cy, 1.1 * k, P.red, TOP);
  };
  const miniV = (cx, cy) => {
    F.add([rectRing(cx - 4.4 * k, cy - 4.4 * k, cx + 4.4 * k, cy + 4.4 * k)], P.ink, TOP);
    F.add([rectRing(cx - 4 * k, cy - 4 * k, cx + 4 * k, cy + 4 * k)], P.parchment, TOP);
    F.hex(cx, cy, 2.8 * k, P.gold, TOP);
    F.hex(cx, cy, 1.1 * k, P.red, TOP);
  };
  miniH(midX, y1 - c); miniH(midX, y0 + c);
  miniV(x0 + c, midY); miniV(x1 - c, midY);

  return F.collection();
}

// ---------------------------------------------------------------------------
// Sea creatures (hex mosaics). Shapes are in "creature design units" and
// scaled by 0.2 design px per unit, exactly as in the mockup.
// ---------------------------------------------------------------------------
const ell = (x, y, cx, cy, rx, ry, rot = 0) => {
  const c = Math.cos(rot), s = Math.sin(rot);
  const u = (x - cx) * c + (y - cy) * s, v = -(x - cx) * s + (y - cy) * c;
  return (u * u) / (rx * rx) + (v * v) / (ry * ry) <= 1;
};

function tube(x, y, P, R) {
  let best = { d: 1e9 }, acc = 0;
  for (let i = 0; i < P.length - 1; i++) {
    const [ax, ay] = P[i], [bx, by] = P[i + 1];
    const vx = bx - ax, vy = by - ay, L2 = vx * vx + vy * vy, L = Math.sqrt(L2);
    let t = ((x - ax) * vx + (y - ay) * vy) / L2;
    t = Math.max(0, Math.min(1, t));
    const px = ax + t * vx, py = ay + t * vy;
    const dist = Math.hypot(x - px, y - py);
    const rr = R[i] + (R[i + 1] - R[i]) * t;
    const d = dist - rr;
    if (d < best.d) {
      const cr = vx * (y - ay) - vy * (x - ax);
      best = { d, rr, dist, side: Math.sign(cr), s: acc + t * L, u: (i + t) / (P.length - 1) };
    }
    acc += L;
  }
  return best;
}

/** Calls emit(x, y, r, colour) for each hex of a pointy-top grid where fn returns a colour. */
function hexGrid(x0, y0, x1, y1, r, fn, gap, emit) {
  const dx = S3 * r, dy = 1.5 * r;
  let row = 0;
  for (let y = y0; y <= y1; y += dy, row++) {
    for (let x = x0 + (row & 1 ? dx / 2 : 0); x <= x1; x += dx) {
      const c = fn(x, y);
      if (c) emit(x, y, r * gap, c);
    }
  }
}

const CREATURES = {
  // anchor = the creature-unit point placed at the creature's position
  mermaid: {
    anchor: [160, 330],
    draw(emit, rnd) {
      const P = PALETTE, INK = P.ink;
      const pick = (a) => a[Math.floor(rnd() * a.length)];
      const rock = ['#8a8a86', '#76766f', '#9b9b95', '#6a6a64'];
      hexGrid(100, 340, 230, 395, 5, (x, y) => (ell(x, y, 160, 368, 58, 22) ? pick(rock) : null), 0.93,
        (x, y, r, c) => emit(x, y, r, c, 0));
      const ox = 150, oy = 330;
      const tailP = [[0, 2], [6, 20], [22, 34], [44, 40], [64, 36], [76, 28]], tailR = [13, 13, 11, 8, 5, 3];
      const hairC = ['#b5542c', '#9c4322', '#c8693a'];
      hexGrid(100, 250, 240, 390, 1.9, (X, Y) => {
        const x = X - ox, y = Y - oy;
        if (ell(x, y, 5, -60, 1.6, 1.6)) return INK;
        if (ell(x, y, -3, -27, 4.5, 4) || ell(x, y, 7, -27, 4.5, 4)) return Math.floor(x + y) % 2 ? '#e07a5f' : '#f2a07b';
        if (ell(x, y, 1, -58, 9, 11)) return '#ecc9a0';
        if (tube(x, y, [[9, -38], [20, -26], [25, -14]], [3, 2.6, 2.4]).d < 0) return '#e3bd92';
        if (tube(x, y, [[-9, -38], [-17, -22], [-20, -6]], [3, 2.6, 2.6]).d < 0) return '#e3bd92';
        const hairT = tube(x, y, [[-2, -68], [-12, -56], [-16, -36], [-20, -16], [-14, -6]], [11, 11, 9, 6, 3]);
        if (hairT.d < 0 && !(x > 0 && y > -62)) {
          const i = Math.floor(hairT.s / 4 + x / 5) % 3;
          return hairC[i < 0 ? 0 : i];
        }
        if (ell(x, y, 0, -44, 4, 5)) return '#e3bd92';
        if (ell(x, y, 1, -20, 12, 19)) return '#ecc9a0';
        const t = tube(x, y, tailP, tailR);
        if (t.d < 0) {
          if (t.d > -1.4) return '#1f5e56';
          return ['#2f8f83', '#3aa596', '#257a70'][(Math.floor(t.s / 3.5) + Math.floor(t.dist)) % 3];
        }
        if (tube(x, y, [[74, 29], [86, 14], [96, 4]], [4, 7, 3]).d < 0) return P.gold;
        if (tube(x, y, [[74, 29], [90, 38], [102, 40]], [4, 7, 3]).d < 0) return '#c99632';
        return null;
      }, 0.9, emit);
    },
  },
  serpent: {
    anchor: [420, 290],
    draw(emit) {
      const P = PALETTE, INK = P.ink;
      const sp = [[322, 330], [328, 312], [336, 302], [346, 298], [356, 302], [364, 312], [370, 330], [382, 334],
        [386, 310], [394, 294], [404, 288], [414, 294], [422, 310], [426, 334], [440, 336], [444, 312], [446, 290],
        [452, 270], [462, 256], [474, 248]];
      const sr = sp.map((p, i) => 4.2 + i * 0.42);
      const WL = 324; // waterline: body below it is hidden
      hexGrid(310, 215, 520, 345, 2.1, (x, y) => {
        if (ell(x, y, 480, 239, 2.2, 2.2)) return INK;
        if (ell(x, y, 480, 239, 4, 3.6)) return P.gold;
        if (y > 249 && y < 252 && x > 480 && x < 503 && Math.round(x) % 4 < 2) return '#f3ead2';
        if (ell(x, y, 486, 243, 22, 10, 0.15)) return y > 246 ? '#9cbf88' : '#3f6e5c';
        if (ell(x, y, 490, 257, 17, 5, 0.1)) return '#7fa66c';
        if (ell(x, y, 466, 230, 6, 3, -0.7) || ell(x, y, 462, 238, 6, 3, -0.4)) return P.red;
        if (y > WL) return null;
        const t = tube(x, y, sp, sr);
        if (t.d < 0) {
          if (t.side > 0 && t.dist > t.rr * 0.35) return '#cbd9a6';
          if (t.d > -1.2) return '#2c4f42';
          return Math.floor(t.s / 5) % 2 ? '#3f6e5c' : '#4f8570';
        }
        if (t.side < 0 && t.d < 4.5 && Math.sin(t.s * 0.55) > 0.35 && t.u < 0.95) return P.red;
        return null;
      }, 0.9, emit);
      // foam where the humps meet the water, as small white hexes
      for (const [fx, fy] of [[318, 326], [364, 327], [378, 330], [420, 330], [436, 332]]) {
        for (let i = 0; i < 5; i++) emit(fx + i * 4.5, fy - (i % 2) * 2.5, 1.9, '#f4f1e6');
      }
    },
  },
};

export function buildCreaturesGeoJSON(sheet, creatures = DEFAULT_CREATURES) {
  const { x0, y1, kx, ky, k } = sheetFrame(sheet);
  const F = new FeatureList();
  for (const c of creatures) {
    const def = CREATURES[c.id];
    if (!def) continue;
    const [px, py] = c.lngLat ? toM(c.lngLat) : [x0 + c.at[0] * 650 * kx, y1 - c.at[1] * 430 * ky];
    const s = 0.2 * k * (c.size ?? 1); // metres per creature unit
    const [ax, ay] = def.anchor;
    // top = 0 for backgrounds (the mermaid's rock), 1 for the creature itself
    def.draw((x, y, r, colour, top = 1) => {
      F.hex(px + (x - ax) * s, py - (y - ay) * s, r * s, colour, { creature: c.id, top });
    }, seeded(11));
  }
  return F.collection();
}

// ---------------------------------------------------------------------------
// Printed furniture: title, compass and scale bar, drawn on the paper as map
// geometry (lettering included), so they pan and zoom with the sheet.
// Positions use the mockup's design px (680 x 460 canvas, sheet edge at 15 px).
// ---------------------------------------------------------------------------
const UNITS = {
  leagues: { name: 'Leagues', m: 4828.032 },
  miles: { name: 'Miles', m: 1609.344 },
  km: { name: 'Kilometres', m: 1000 },
};

const ringArea = (r) => { let a = 0; for (let i = 0, n = r.length; i < n; i++) { const [x1, y1] = r[i], [x2, y2] = r[(i + 1) % n]; a += x1 * y2 - x2 * y1; } return a / 2; };
const inRing = ([x, y], r) => {
  let inside = false;
  for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const [xi, yi] = r[i], [xj, yj] = r[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
};

/** Glyph contours -> list of polygons [outer, ...holes] */
function glyphPolygons(rings) {
  if (!rings.length) return [];
  const areas = rings.map(ringArea);
  const big = areas.reduce((m, a, i) => (Math.abs(a) > Math.abs(areas[m]) ? i : m), 0);
  const sign = Math.sign(areas[big]);
  const polys = rings.map((r, i) => (Math.sign(areas[i]) === sign ? [r] : null));
  rings.forEach((r, i) => {
    if (Math.sign(areas[i]) === sign) return;
    const host = polys.findIndex((p, j) => p && inRing(r[0], rings[j]));
    if (host >= 0) polys[host].push(r);
  });
  return polys.filter(Boolean);
}

function textWidth(str, font, size) {
  const f = GLYPHS[font];
  return [...str].reduce((w, ch) => w + (f.g[ch]?.a ?? f.em * 0.3), 0) * (size / f.em);
}

/** Adds text as polygons. (x, y) is the baseline start (or middle) in metres; size in metres. */
function addText(F, str, font, size, x, y, fill, { anchor = 'start', dx = 0, dy = 0, ...extra } = {}) {
  const f = GLYPHS[font], s = size / f.em;
  let cx = (anchor === 'middle' ? x - textWidth(str, font, size) / 2 : x) + dx;
  for (const ch of str) {
    const g = f.g[ch];
    if (g) {
      for (const poly of glyphPolygons(g.r)) {
        const rings = poly.map((r) => { const m = r.map(([gx, gy]) => [cx + gx * s, y + dy + gy * s]); m.push(m[0]); return m; });
        F.add(rings, fill, extra);
      }
    }
    cx += (g?.a ?? f.em * 0.3) * s;
  }
}

// ---------------------------------------------------------------------------
// The key: a full-height printed column over the eastern sea. Swatches match the
// map style (land cover swatches are each class's average colour). The compass and
// scale bar sit at its top. Sizes are in design px and shrink to fit the column.
// ---------------------------------------------------------------------------
export const KEY_SECTIONS = [
  { title: 'Settlements', items: [
    ['Capital', { hex: '#e3c15a', r: 3.6, raised: true, gold: true }],
    ['City', { hex: '#4f7a3a', r: 3.6, raised: true }],
    ['Settlement', { hex: '#9cc160', r: 2.8 }],
    ['Trade port 3:1, 2:1', { dot: '#f3e7c9', r: 3.1, ring: '#2b2418' }],
    ['Natural harbour', { dot: '#cfe1ea', r: 3.1, ring: '#2b2418' }],
  ] },
  { title: 'Lands', lands: [['Fields', '#e3c15a'], ['Forest', '#4f7a3a'], ['Pasture', '#9cc160'],
    ['Hills', '#c0643a'], ['Mountains', '#8a8a86'], ['Desert', '#d9b26a']] },
  { title: 'Roads and paths', items: [
    ['King\u2019s road', { line: '#a8361f', w: 1.3, casing: '#e8dcc0' }],
    ['Major road', { line: '#8a6a45', w: 1.0, casing: '#e8dcc0' }],
    ['Minor road', { line: '#9c7a52', w: 0.6 }],
    ['Mountain trail', { line: '#2f6b3a', w: 0.8, dash: [2, 1.4] }],
    ['Desert trail', { line: '#8a5a1c', w: 1.0, dash: [0.6, 1.4] }],
    ['Footpath', { line: '#5e7f8f', w: 0.6, dash: [1.4, 1.4] }],
  ] },
  { title: 'Crossings', items: [
    ['Bridge', { dot: '#e0ac3c', r: 2.1 }],
    ['Footbridge', { dot: '#2f6b3a', r: 1.7 }],
    ['Ford, stepping stones', { dot: '#3f7fb0', r: 1.7 }],
    ['Ferry crossing', { dot: '#2e5f8a', r: 1.7 }],
  ] },
  { title: 'Water routes', items: [
    ['Trade route by sea', { line: '#1d3f5e', w: 0.8, dash: [2.8, 1.8] }],
    ['River boat', { line: '#2e5f8a', w: 1.0, dash: [0.6, 1.4] }],
    ['Lake ferry', { line: '#2e5f8a', w: 0.8, dash: [2, 1.4] }],
    ['Dock or ferry landing', { dot: '#2e5f8a', r: 1.5 }],
  ] },
  { title: 'Woodland', items: [
    ['Broadleaf', { rect: '#34562a' }],
    ['Conifer, pinewood', { rect: '#1e3a2a' }],
    ['Lone or hedgerow tree', { dot: '#35512a', r: 1.9, ring: '#26391d' }],
  ] },
  { title: 'Farmland', items: [
    ['Ripe grain', { rect: '#d4b460' }],
    ['Green crop', { rect: '#7ea650' }],
    ['Ploughed', { rect: '#846242' }],
    ['Hedgerow', { line: '#3f5a2c', w: 1.4 }],
    ['Dry stone wall', { line: '#6b665d', w: 0.7 }],
    ['Farmstead', { rect: '#c9a865', ring: '#6e5130' }],
    ['Scarecrow', { scarecrow: true }],
  ] },
  { title: 'Fells and pasture', items: [
    ['In-bye grass, walled', { rect: '#92b860' }],
    ['Rough grazing', { rect: '#acb070' }],
    ['Bracken', { rect: '#a6723e' }],
    ['Heather', { rect: '#a0867a' }],
    ['Wet meadow, reeds', { rect: '#76a470' }],
    ['Rock and scree', { rect: '#aea68e' }],
    ['Barn or hut', { rect: '#8f8c86', ring: '#4a463f' }],
  ] },
  { title: 'Water depth', depth: ['#a8d3e5', '#97c9e0', '#84bdd9', '#72b0d0', '#62a2c6', '#4a88b0'] },
];

/**
 * Draws the key column into F. `at` = [left, right] in design px (the sheet spans 15-665).
 * The sections flow into `columns` side-by-side columns, balanced by height; everything
 * is then scaled as large as fits the column's width and height, and the rows spread to
 * fill the height, so the column is used edge to edge. Returns where the compass and
 * scale bar go: at the top of the column, the compass centred with the scale bar centred
 * beneath it, above the "Key" heading.
 */
function buildKey(F, D, k, { at = [500, 652], top = 24, bottom = 436, sections = KEY_SECTIONS, title = 'Key',
  columns = 1, fit = true } = {}) {
  const P = PALETTE;
  let [kx0, kx1] = at;
  const panel = '#f3e7c9';
  // Base sizes in design px at scale 1.
  const B = { title: 14, head: 10, row: 7.4, text: 5.4, headText: 6.2, lands: 13, depth: 13, gap: 3,
    foot: 62, pad: 6, gutter: 8, swatch: 14 }; // `foot` = the compass and scale band, at the top
  const M = (v) => v * k; // design px -> metres
  const secH = (sec) => B.gap + B.head + (sec.items ? sec.items.length * B.row : sec.lands ? 2 * B.lands : B.depth);

  // Flow the sections into columns, keeping their order, splitting as evenly as possible.
  const cols = [[]];
  const totalH = sections.reduce((n, sec) => n + secH(sec), 0);
  let acc = 0;
  for (const sec of sections) {
    if (cols.length < columns && acc >= (totalH * cols.length) / columns - secH(sec) / 2 && cols.at(-1).length) cols.push([]);
    cols.at(-1).push(sec);
    acc += secH(sec);
  }
  const colH = cols.map((c) => c.reduce((n, sec) => n + secH(sec), 0));

  // The widest thing in any column, at scale 1: swatch + label, or a heading.
  const w1 = (t, font, size) => textWidth(t, font, M(size)) / k;
  const needW = Math.max(
    ...sections.flatMap((sec) => (sec.items ?? []).map(([t]) => B.swatch + 4 + w1(t, 'body', B.text))),
    ...sections.map((sec) => w1(sec.title, 'title', B.headText)),
    3 * w1('Mountains', 'body', 4.8) + 6,
  );
  // Hug the content: the height sets the size, then the left edge comes in so the column
  // is only as wide as its widest row (keeping the right edge, by the sheet's border).
  if (fit) {
    const sH = (bottom - top - 2 * B.pad) / (B.title + Math.max(...colH) + B.foot);
    const wantW = cols.length * (needW + 2) * sH + (cols.length - 1) * B.gutter + 2 * B.pad + 4 * sH;
    kx0 = Math.max(kx0, kx1 - wantW);
  }
  const innerW = kx1 - kx0 - 2 * B.pad;
  const colW = (innerW - (cols.length - 1) * B.gutter) / cols.length;
  const availH = bottom - top - 2 * B.pad;
  // As large as fits both ways; then spread the rows to fill any height left over.
  const s = Math.min(colW / (needW + 2), availH / (B.title + Math.max(...colH) + B.foot));
  const stretch = Math.max(1, (availH - (B.title + B.foot) * s) / (Math.max(...colH) * s));

  // The panel: parchment with a double ink rule, printed over the sea.
  const frame = (x0, y0, x1, y1, w, fill) => {
    const [a, b] = D(x0, y0), [c, d] = D(x1, y1), t = M(w);
    F.add([rectRing(a, d, c, b), rectRing(a + t, d + t, c - t, b - t).reverse()], fill, { top: 0 });
  };
  { const [a, b] = D(kx0, top), [c, d] = D(kx1, bottom); F.add([rectRing(a, d, c, b)], panel, { top: 0 }); }
  frame(kx0, top, kx1, bottom, 0.6, P.ink);
  frame(kx0 + 2.2, top + 2.2, kx1 - 2.2, bottom - 2.2, 0.25, P.ink);
  const hrule = (x0, x1, y) => { const [a, yy] = D(x0, y), [c] = D(x1, y); F.add([rectRing(a, yy - M(0.15), c, yy + M(0.15))], P.ink, { top: 1 }); };
  const text = (t, font, size, x, y, opts = {}) => { const [mx, my] = D(x, y); addText(F, t, font, M(size), mx, my, P.ink, { top: 3, ...opts }); };

  const lx = kx0 + B.pad, rx = kx1 - B.pad;
  // The compass and scale band comes first, at the top of the column.
  const bandTop = top + B.pad, cr = 9 * s;
  let y0 = bandTop + B.foot * s;
  { // a light grey rule between the north arrow and scale bar and the key itself
    const [a, yy] = D(lx + 10 * s, y0 - 3 * s), [c] = D(rx - 10 * s, y0 - 3 * s);
    F.add([rectRing(a, yy - M(0.2 * s), c, yy + M(0.2 * s))], '#b3ab9c', { top: 1 });
  }
  y0 += 2 * s;
  text(title, 'title', 10 * s, (kx0 + kx1) / 2, y0 + 10 * s, { anchor: 'middle' });
  y0 += B.title * s;
  hrule(lx + 6 * s, rx - 6 * s, y0 - 2 * s);

  const ts = B.text * s, sw = B.swatch * s;
  const swatch = (spec, x, yc) => {
    const [x0, cy] = D(x, yc), x1 = x0 + M(sw), xm = (x0 + x1) / 2;
    if (spec.rect) {
      const h = M(4.6 * s);
      if (spec.ring) F.add([rectRing(x0 - M(0.3), cy - h / 2 - M(0.3), x1 + M(0.3), cy + h / 2 + M(0.3))], spec.ring, { top: 1 });
      F.add([rectRing(x0, cy - h / 2, x1, cy + h / 2)], spec.rect, { top: 2 });
    } else if (spec.line) {
      const w = M(spec.w * s);
      if (spec.casing) F.add([rectRing(x0, cy - w / 2 - M(0.7 * s), x1, cy + w / 2 + M(0.7 * s))], spec.casing, { top: 1 });
      if (spec.dash) {
        const [on, off] = spec.dash.map((v) => M(v * s));
        for (let a = x0; a < x1; a += on + off) F.add([rectRing(a, cy - w / 2, Math.min(a + on, x1), cy + w / 2)], spec.line, { top: 2 });
      } else F.add([rectRing(x0, cy - w / 2, x1, cy + w / 2)], spec.line, { top: 2 });
    } else if (spec.dot) {
      const r = M(spec.r * s);
      F.add([circleRing(xm, cy, r + M(0.35 * s))], spec.ring ?? P.ink, { top: 1 });
      F.add([circleRing(xm, cy, r)], spec.dot, { top: 2 });
    } else if (spec.hex) {
      const r = M(spec.r * s);
      if (spec.raised) F.hex(xm + M(0.6 * s), cy - M(0.6 * s), r, '#1e1a14', { top: 1, op: 0.6 });
      F.hex(xm, cy, r + M((spec.gold ? 0.7 : 0.35) * s), spec.gold ? P.gold : P.ink, { top: 1 });
      F.hex(xm, cy, r, spec.hex, { top: 2 });
      if (spec.raised) { F.hex(xm, cy, r * 0.55 + M(0.2 * s), P.ink, { top: 2 }); F.hex(xm, cy, r * 0.55, spec.hex, { top: 3 }); }
    } else if (spec.scarecrow) {
      const b = M(0.55 * s);
      F.add([rectRing(xm - b / 2, cy - M(3 * s), xm + b / 2, cy + M(3 * s))], '#5a3f22', { top: 2 });
      F.add([rectRing(xm - M(2.6 * s), cy + M(1 * s), xm + M(2.6 * s), cy + M(1 * s) + b)], '#5a3f22', { top: 2 });
      F.add([circleRing(xm, cy + M(3 * s), M(1.1 * s))], '#d8b25c', { top: 3 });
    }
  };

  let lowest = y0;
  cols.forEach((col, ci) => {
    const cx0 = lx + ci * (colW + B.gutter), cx1 = cx0 + colW;
    let y = y0;
    // Rows stay close together (a little loosened at most); the spare height goes
    // between the groups, so each group reads as one block.
    const u = s * Math.min(stretch, 1.15);
    const spare = bottom - B.pad - y0 - colH[ci] * u;
    const between = col.length > 1 ? Math.min(Math.max(spare / (col.length - 1), 0), 26 * s) : 0;
    col.forEach((sec, si) => {
      if (si > 0) y += between;
      y += B.gap * u;
      text(sec.title, 'title', B.headText * s, cx0, y + 7 * s);
      y += B.head * u;
      if (sec.items) {
        for (const [label, spec] of sec.items) {
          const yc = y + (B.row * u) / 2;
          swatch(spec, cx0, yc);
          text(label, 'body', ts, cx0 + sw + 4 * s, yc + ts * 0.32);
          y += B.row * u;
        }
      } else if (sec.lands) {
        const cw = colW / 3;
        sec.lands.forEach(([name, colr], i) => {
          const cx = cx0 + cw * (i % 3 + 0.5), cy = y + Math.floor(i / 3) * B.lands * u + 4.5 * s;
          const [hx, hy] = D(cx, cy);
          F.hex(hx, hy, M(3.9 * s) + M(0.35 * s), P.ink, { top: 1 });
          F.hex(hx, hy, M(3.9 * s), colr, { top: 2 });
          text(name, 'body', 4.8 * s, cx, cy + 8.4 * s, { anchor: 'middle' });
        });
        y += B.lands * 2 * u;
      } else if (sec.depth) {
        const n = sec.depth.length, bw = colW / n, h = 4.6 * s;
        sec.depth.forEach((colr, i) => {
          const [a, b] = D(cx0 + i * bw, y + 1 * s), [c, d] = D(cx0 + (i + 1) * bw, y + 1 * s + h);
          F.add([rectRing(a, d, c, b)], colr, { top: 2 });
        });
        { const [a, b] = D(cx0, y + 1 * s), [c, d] = D(cx1, y + 1 * s + h), t = M(0.25 * s);
          F.add([rectRing(a - t, d - t, c + t, b + t), rectRing(a, d, c, b).reverse()], P.ink, { top: 3 }); }
        text('Shallow', 'body', 4.8 * s, cx0, y + h + 6.5 * s);
        text('Deep', 'body', 4.8 * s, cx1 - w1('Deep', 'body', 4.8 * s), y + h + 6.5 * s);
        y += B.depth * u;
      }
    });
    lowest = Math.max(lowest, y);
  });
  // A thin rule between the columns.
  if (cols.length > 1) {
    for (let ci = 1; ci < cols.length; ci++) {
      const gx = lx + ci * (colW + B.gutter) - B.gutter / 2;
      const [a, b] = D(gx, y0 + 2 * s), [, d] = D(gx, lowest);
      F.add([rectRing(a - M(0.12), d, a + M(0.12), b)], P.ink, { top: 1, op: 0.5 });
    }
  }
  // The compass centred at the top, the scale bar centred beneath it.
  const mid = (lx + rx) / 2;
  return {
    compass: { at: [mid, bandTop + cr + 9 * s], r: cr },
    scale: { cx: mid, y: bandTop + 2 * cr + 26 * s, maxPx: (rx - lx) * 0.8, size: 5.4 * s },
  };
}

export function buildFurnitureGeoJSON(sheet, {
  title = 'Catan', subtitle = 'Traveller’s guide', unit = 'leagues', showTitle = true, showCompass = true, showScale = true,
  key = true, // the printed key column over the eastern sea, with the compass and scale at its top; false to leave it off
  halo = PALETTE.parchment, // light outline behind dark lettering, so it reads on a dark sea; null to turn off
} = {}) {
  const P = PALETTE;
  const { x0, y1, kx, ky, k } = sheetFrame(sheet);
  const D = (dx, dy) => [x0 + (dx - 15) * kx, y1 - (dy - 15) * ky]; // design px -> metres
  const F = new FeatureList();
  const L = (n, more = {}) => ({ top: n, ...more });
  // The key column, if wanted; it decides where the compass and scale bar go.
  const foot = key ? buildKey(F, D, k, key === true ? {} : key) : null;
  // Dark text with a parchment halo underneath (halo on level 0, text on level 1)
  const inkText = (str, font, size, x, y, fill, opts = {}) => {
    if (halo) {
      const o = 0.9 * k;
      for (let a = 0; a < 16; a++) {
        const ang = (a / 16) * 2 * Math.PI;
        addText(F, str, font, size, x, y, halo, { ...opts, dx: o * Math.cos(ang), dy: o * Math.sin(ang), top: 0 });
      }
    }
    addText(F, str, font, size, x, y, fill, { ...opts, top: 1 });
  };

  if (showTitle) {
    const [tx, ty] = D(38, 62);
    const o = 1.5 * k;
    for (let a = 0; a < 32; a++) {
      const ang = (a / 32) * 2 * Math.PI;
      addText(F, title, 'title', 34 * k, tx, ty, '#e9b949', { dx: o * Math.cos(ang), dy: o * Math.sin(ang), top: 0 });
    }
    addText(F, title, 'title', 34 * k, tx, ty, P.red, L(1));
    P.terrain.forEach((c, i) => {
      const [hx, hy] = D(45 + i * 9, 78);
      if (halo) F.hex(hx, hy, 5.8 * k, halo, L(0));
      F.hex(hx, hy, 5 * k, P.ink, L(0));
      F.hex(hx, hy, 4.6 * k, c, L(1));
    });
    const [sx, sy] = D(91, 82);
    inkText(subtitle, 'body', 13 * k, sx, sy, '#4a3420');
  }

  if (showCompass) {
    const [cx, cy] = foot ? D(...foot.compass.at) : D(624, 58);
    const r = (foot ? foot.compass.r : 11) * k, C = { compass: 1 };
    F.hex(cx, cy, r + 0.4 * k, P.ink, L(0, C));
    F.hex(cx, cy, r - 0.4 * k, P.parchment, L(1, C));
    F.add([hexRing(cx, cy, 0.72 * r + 0.2 * k), hexRing(cx, cy, 0.72 * r - 0.2 * k).reverse()], P.ink, L(2, C));
    const cs = r / (11 * k); // the compass's own scale (smaller in the key)
    const w = 3 * k * cs, tri = (ty, sx, fill) => F.add([[[cx, cy + ty], [cx + sx, cy], [cx, cy], [cx, cy + ty]]], fill, L(2, C));
    tri(r, w, P.red); tri(r, -w, P.gold); tri(-r, w, P.parchment); tri(-r, -w, P.ink);
    F.hex(cx, cy, 1.6 * k * cs, P.red, L(3, C));
    if (foot) addText(F, 'N', 'title', 11 * k * cs, cx, cy + r + 3 * k * cs, P.ink, { anchor: 'middle', compass: 1, top: 1 });
    else inkText('N', 'title', 11 * k, cx, cy + r + 3 * k, P.ink, { anchor: 'middle', compass: 1 });
  }

  if (showScale) {
    // A printed scale is true at every zoom, because it zooms with the map.
    const u = UNITS[unit] || UNITS.leagues;
    const latC = toLL([0, (y1 + sheetFrame(sheet).y0) / 2])[1];
    const cosLat = Math.cos((latC * Math.PI) / 180);
    const barPx = foot ? foot.scale.maxPx : 69.3;              // the space the bar may take
    const maxD = (barPx * k * cosLat) / u.m;
    const p = 10 ** Math.floor(Math.log10(maxD));
    const dist = (foot ? [5, 4, 3, 2.5, 2, 1.5, 1] : [4, 2, 1]).map((f) => f * p).find((d) => d <= maxD);
    const len = (dist * u.m) / cosLat;                          // mercator metres
    // In the key the bar is centred on cx; on its own it starts at a fixed spot.
    const [lx, by] = foot ? (([x, y]) => [x - len / 2, y])(D(foot.scale.cx, foot.scale.y)) : D(555.67, 398);
    const hw = len / 8, hr = hw / S3, ls = foot ? foot.scale.size : 11; // label size, design px
    for (let i = 0; i < 8; i++) {
      const hx = lx + hw / 2 + i * hw;
      if (halo && !foot) F.hex(hx, by, hr + 0.8 * k, halo, L(0));
      F.hex(hx, by, hr, P.ink, L(foot ? 1 : 0));
      F.hex(hx, by, hr - 0.5 * k * (foot ? 0.5 : 1), Math.floor(i / 2) % 2 === 0 ? P.ink : P.parchment, L(foot ? 2 : 1));
    }
    const fmt = (n) => (n >= 10 ? Math.round(n).toLocaleString('en-GB') : +n.toPrecision(3) + '');
    const labY = foot ? by - hr - ls * 1.1 * k : D(0, 416)[1];
    const capY = foot ? by + hr + ls * 0.55 * k : D(0, 386)[1];
    const lab = (x, t) => (foot ? addText(F, t, 'body', ls * k, x, labY, P.ink, { anchor: 'middle', top: 3 })
      : inkText(t, 'body', 11 * k, x, labY, P.ink, { anchor: 'middle' }));
    lab(lx, '0');
    if (fmt(dist / 4).length <= 3) lab(lx + len / 4, fmt(dist / 4));
    lab(lx + len / 2, fmt(dist / 2));
    lab(lx + len, fmt(dist));
    if (foot) addText(F, u.name, 'body', ls * k, lx + len / 2, capY, P.ink, { anchor: 'middle', top: 3 });
    else inkText(u.name, 'body', 11 * k, lx + len / 2, capY, P.ink, { anchor: 'middle' });
  }

  return F.collection();
}

// ---------------------------------------------------------------------------
// One call to add everything
// ---------------------------------------------------------------------------
export function addCatanFurniture(map, opts) {
  const {
    maplibregl = globalThis.maplibregl,
    sheet,
    beforeId,              // insert all Catan layers below this layer (e.g. your labels)
    table = true,          // dark "table" beyond the paper
    limitPan = true,       // stop panning far off the paper
    title, subtitle,
    key = true,            // printed key column over the eastern sea; false for none
    unit = 'leagues',      // printed scale bar unit: 'leagues' | 'miles' | 'km'
    popupClassName = 'catan-popup',
  } = opts;
  if (!sheet) throw new Error('addCatanFurniture: `sheet` [west, south, east, north] is required');
  const creatures = [...(opts.creatures || DEFAULT_CREATURES)];

  // One layer per `top` level so upper parts fully cover lower ones
  // (MapLibre draws fill edges in a separate pass within one layer).
  const fillLayers = (id, levels) => levels.forEach((top) => map.addLayer({
    id: top ? `${id}-${top}` : id,
    type: 'fill',
    source: id,
    filter: ['==', ['coalesce', ['get', 'top'], 0], top],
    layout: { 'fill-sort-key': ['get', 'z'] },
    paint: { 'fill-color': ['get', 'fill'], 'fill-opacity': ['coalesce', ['get', 'op'], 1] },
  }, beforeId));

  map.addSource('catan-sheet', { type: 'geojson', data: buildSheetGeoJSON(sheet, { table }), tolerance: 0 });
  fillLayers('catan-sheet', [0, 1, 2]);
  map.addSource('catan-creatures', { type: 'geojson', data: buildCreaturesGeoJSON(sheet, creatures), tolerance: 0 });
  fillLayers('catan-creatures', [0, 1]);
  map.addSource('catan-furniture', { type: 'geojson', data: buildFurnitureGeoJSON(sheet, { title, subtitle, unit, key }), tolerance: 0 });
  fillLayers('catan-furniture', [0, 1, 2, 3]);

  // Creature lore popups
  const lore = Object.fromEntries(creatures.map((c) => [c.id, c.lore]));
  const creatureLayers = ['catan-creatures', 'catan-creatures-1'];
  map.on('click', creatureLayers, (e) => {
    const id = e.features[0]?.properties.creature;
    if (id && lore[id] && maplibregl) {
      new maplibregl.Popup({ className: popupClassName, maxWidth: '280px' }).setLngLat(e.lngLat).setHTML(lore[id]).addTo(map);
    }
  });

  // Clicking the printed compass resets north
  const furnitureLayers = ['catan-furniture', 'catan-furniture-1', 'catan-furniture-2', 'catan-furniture-3'];
  map.on('click', furnitureLayers, (e) => { if (e.features.some((f) => f.properties.compass)) map.resetNorth(); });

  const hoverable = (e) => e.features.some((f) => f.properties.creature || f.properties.compass);
  [...creatureLayers, ...furnitureLayers].forEach((id) => {
    map.on('mousemove', id, (e) => { if (hoverable(e)) map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', id, () => { map.getCanvas().style.cursor = ''; });
  });

  if (limitPan) {
    const padX = (sheet[2] - sheet[0]) * 0.15, padY = (sheet[3] - sheet[1]) * 0.15;
    map.setMaxBounds([[sheet[0] - padX, sheet[1] - padY], [sheet[2] + padX, sheet[3] + padY]]);
  }

  return {
    /** Move creatures later, e.g. setCreatures([{ id: 'mermaid', lngLat: [x, y], lore: '...' }, ...]) */
    setCreatures(next) {
      creatures.splice(0, creatures.length, ...next);
      next.forEach((c) => { lore[c.id] = c.lore; });
      map.getSource('catan-creatures').setData(buildCreaturesGeoJSON(sheet, next));
    },
  };
}
