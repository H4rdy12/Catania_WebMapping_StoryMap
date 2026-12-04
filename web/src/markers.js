// Hexagon markers for towns, drawn on a canvas when the map first asks for them, so
// there are no image files to ship.
//
//   hex-town-<faction>     settlements: a flat hexagon in the faction's terrain colour
//   hex-city-<faction>     cities: a raised hexagon (a low, truncated pyramid lit from the
//                          north-west), like a game piece standing on the board
//   hex-capital-<faction>  the capital: the raised hexagon with a gold rim
//
// The colours are the terrain hexes printed under the title (catania-furniture.js), so
// the markers, the title and the regions all speak the same language.

export const FACTION_COLOURS = {
  fields: '#e3c15a',
  forest: '#4f7a3a',
  pasture: '#9cc160',
  hills: '#c0643a',
  mountains: '#8a8a86',
  desert: '#d9b26a', // not in the title's row of five; a deeper sand so it reads on the desert
};

const INK = '#3b2a1a';
const PARCHMENT = '#f3e7c9';
const GOLD = '#e0ac3c';
const RATIO = 2; // drawn at 2x for sharp edges on high-density screens

/** Size in CSS pixels (the hexagon's circumradius) for each kind of marker. */
const SIZE = { town: 9, city: 16, capital: 19 };

/**
 * Add every marker image to the map as soon as its style has loaded, before any tiles
 * are laid out (MapLibre doesn't wait for images added later, so towns would stay blank).
 */
export function addTownMarkers(map) {
  const add = (id) => {
    const m = /^hex-(town|city|capital)-(.+)$/.exec(id);
    if (!m || map.hasImage(id)) return;
    const [, kind, faction] = m;
    const colour = FACTION_COLOURS[faction] ?? '#b9a57a';
    const img = kind === 'town' ? flatHex(colour) : raisedHex(colour, kind === 'capital');
    map.addImage(id, img, { pixelRatio: RATIO });
  };
  const addAll = () => {
    for (const faction of Object.keys(FACTION_COLOURS)) {
      for (const kind of ['town', 'city', 'capital']) add(`hex-${kind}-${faction}`);
    }
  };
  const addFarm = () => {
    if (!map.hasImage('scarecrow')) map.addImage('scarecrow', scarecrow(), { pixelRatio: RATIO });
    if (!map.hasImage('smoke')) map.addImage('smoke', smoke(), { pixelRatio: RATIO });
  };
  if (map.isStyleLoaded()) { addAll(); addFarm(); }
  map.on('style.load', () => { addAll(); addFarm(); });
  map.on('styleimagemissing', (e) => add(e.id)); // a faction not in the list above
}

// --- drawing --------------------------------------------------------------------------

function canvas(r) {
  const pad = Math.ceil(r * 0.35) + 4; // room for outline and shadow
  const side = Math.ceil((r + pad) * 2 * RATIO);
  const c = document.createElement('canvas');
  c.width = c.height = side;
  const ctx = c.getContext('2d');
  ctx.scale(RATIO, RATIO);
  ctx.translate(side / RATIO / 2, side / RATIO / 2);
  return { c, ctx };
}

/** Pointy-top hexagon corners around (cx, cy). */
function corners(r, cx = 0, cy = 0) {
  return Array.from({ length: 6 }, (_, i) => {
    const a = (Math.PI / 180) * (60 * i - 90);
    return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  });
}

function path(ctx, pts) {
  ctx.beginPath();
  pts.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
  ctx.closePath();
}

function toImageData({ c, ctx }) {
  return ctx.getImageData(0, 0, c.width, c.height);
}

function flatHex(colour) {
  const r = SIZE.town;
  const k = canvas(r);
  const { ctx } = k;
  // A light parchment halo so the marker reads on any relief, then the hexagon.
  path(ctx, corners(r + 1.6));
  ctx.fillStyle = PARCHMENT;
  ctx.fill();
  path(ctx, corners(r));
  ctx.fillStyle = colour;
  ctx.fill();
  ctx.lineWidth = 1.4;
  ctx.strokeStyle = INK;
  ctx.lineJoin = 'round';
  ctx.stroke();
  // A faint inner line, like the bevelled edge of a board tile.
  path(ctx, corners(r * 0.72));
  ctx.lineWidth = 0.7;
  ctx.strokeStyle = shade(colour, 1.25);
  ctx.stroke();
  return toImageData(k);
}

function raisedHex(colour, capital) {
  const r = capital ? SIZE.capital : SIZE.city;
  const k = canvas(r);
  const { ctx } = k;
  ctx.lineJoin = 'round';
  const base = corners(r);
  // The top face is smaller and lifted, so the piece looks raised from the board.
  const lift = r * 0.16;
  const top = corners(r * 0.52, 0, -lift);

  // Soft shadow on the board, down and to the right (light from the north-west).
  ctx.save();
  ctx.filter = 'blur(1.5px)';
  path(ctx, corners(r, r * 0.12, r * 0.18));
  ctx.fillStyle = 'rgba(30, 20, 10, 0.35)';
  ctx.fill();
  ctx.restore();

  // Parchment halo (gold for the capital) around the base.
  path(ctx, corners(r + (capital ? 3 : 1.8)));
  ctx.fillStyle = capital ? GOLD : PARCHMENT;
  ctx.fill();
  if (capital) {
    ctx.lineWidth = 1;
    ctx.strokeStyle = INK;
    ctx.stroke();
  }

  // Six sloping facets, each lit by how much it faces the light.
  const light = [-Math.SQRT1_2, -Math.SQRT1_2]; // from the north-west (screen y points down)
  for (let i = 0; i < 6; i++) {
    const j = (i + 1) % 6;
    const quad = [base[i], base[j], top[j], top[i]];
    const mx = (base[i][0] + base[j][0]) / 2;
    const my = (base[i][1] + base[j][1]) / 2;
    const len = Math.hypot(mx, my) || 1;
    const facing = (mx / len) * light[0] + (my / len) * light[1]; // -1 away .. 1 towards
    path(ctx, quad);
    ctx.fillStyle = shade(colour, 0.92 + 0.38 * facing);
    ctx.fill();
    ctx.lineWidth = 0.6;
    ctx.strokeStyle = 'rgba(59, 42, 26, 0.55)';
    ctx.stroke();
  }

  // The raised top, a little brighter than the base colour, with a crisp rim.
  path(ctx, top);
  ctx.fillStyle = shade(colour, 1.18);
  ctx.fill();
  ctx.lineWidth = 0.9;
  ctx.strokeStyle = INK;
  ctx.stroke();
  // A tiny highlight on the lit edge of the top.
  ctx.beginPath();
  ctx.moveTo(...top[4]);
  ctx.lineTo(...top[5]);
  ctx.lineTo(...top[0]);
  ctx.lineWidth = 0.8;
  ctx.strokeStyle = 'rgba(255, 248, 225, 0.8)';
  ctx.stroke();

  // Outline of the whole piece.
  path(ctx, base);
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = INK;
  ctx.stroke();
  return toImageData(k);
}

/** Lighten (f > 1) or darken (f < 1) a #rrggbb colour. */
function shade(hex, f) {
  const n = parseInt(hex.slice(1), 16);
  const ch = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((v) =>
    Math.round(f >= 1 ? v + (255 - v) * (f - 1) : v * f),
  );
  return `rgb(${ch.map((v) => Math.max(0, Math.min(255, v))).join(',')})`;
}

/** A tiny scarecrow for the wheat fields (z15+): a post, an arm bar, a straw hat. */
function scarecrow() {
  const w = 14 * RATIO;
  const c = document.createElement('canvas');
  c.width = w; c.height = w;
  const g = c.getContext('2d');
  g.scale(RATIO, RATIO);
  g.lineCap = 'round';
  g.strokeStyle = 'rgba(30, 22, 12, 0.35)'; // shadow
  g.lineWidth = 2;
  g.beginPath(); g.moveTo(8, 4); g.lineTo(8, 13); g.moveTo(4, 7); g.lineTo(12, 7); g.stroke();
  g.strokeStyle = '#5a3f22';
  g.lineWidth = 1.6;
  g.beginPath(); g.moveTo(7, 3); g.lineTo(7, 12); g.moveTo(3, 6); g.lineTo(11, 6); g.stroke();
  g.fillStyle = '#a4472f'; // coat
  g.fillRect(5.5, 5, 3, 3.5);
  g.fillStyle = '#d8b25c'; // straw hat
  g.beginPath(); g.ellipse(7, 3, 2.6, 1.2, 0, 0, Math.PI * 2); g.fill();
  return g.getImageData(0, 0, w, w);
}

/** A faint wisp of kiln smoke drifting off to the north-east (z15+). */
function smoke() {
  const w = 26 * RATIO, h = 26 * RATIO;
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const g = c.getContext('2d');
  g.scale(RATIO, RATIO);
  const puffs = [[3, 22, 2.6, 0.55], [7, 17, 3.4, 0.45], [12, 12, 4.2, 0.35], [18, 7, 5, 0.22]];
  for (const [x, y, r, a] of puffs) {
    g.fillStyle = `rgba(120, 112, 104, ${a})`;
    g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill();
  }
  return g.getImageData(0, 0, w, h);
}