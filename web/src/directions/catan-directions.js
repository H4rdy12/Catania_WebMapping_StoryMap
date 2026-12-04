/**
 * Hexle Maps: the Catania journey planner.
 *
 * A brass compass button (bottom-left) opens a torn scrap of paper. Click the
 * map twice (A, then B) or type two places; the fastest route for the chosen
 * way of travelling is inked onto the map as a red dashed line, with travel
 * days counted the way a tabletop campaign counts them.
 *
 * Everything runs in the browser from one small file built by
 * `make routing` (pipeline/build_routing.py): no routing server.
 *
 * Usage:
 *   import { addCatanDirections } from './directions/catan-directions.js';
 *   const journey = await addCatanDirections(map, { maplibregl, url: asset('tiles/routing.json') });
 *   journey.isPicking(); // true while the card is waiting for map clicks
 */

// ---------------------------------------------------------------------------
// Tuning: travel speeds and rules. Change freely; no rebuild needed.
// ---------------------------------------------------------------------------
export const LEAGUE_M = 4828.032;
export const HOURS_PER_DAY = 8; // a travel day on land; ships sail on through the night

const BOATS = {
  sea_lane: { kmh: 8, label: 'the sea lane' },
  river_boat: { kmh: 6, label: 'the river boat' },
  lake_ferry: { kmh: 5, label: 'the lake ferry', wait: 0.5 },
};

// kmh: speed on the flat. kinds: which links each mode may use, and how much
// slower than flat-road speed each one is. climb/descent: metres per extra hour
// (Naismith-style). noCross: crossings the mode can't use.
export const MODES = {
  foot: {
    label: 'On foot', kmh: 4.8, climb: 600, descent: 1500, offroadKmh: 3,
    kinds: { kings_road: 1, major_road: 1, minor_road: 1, footpath: 0.95, lakeside_walk: 0.95, desert_trail: 0.8,
      mountain_trail: 0.75, summit_trail: 0.65, quay: 1, lake_ferry: 'boat' },
    noCross: [],
  },
  horse: {
    label: 'Horse', kmh: 8, climb: 700, descent: 1600, offroadKmh: 5,
    kinds: { kings_road: 1, major_road: 1, minor_road: 0.95, footpath: 0.8, lakeside_walk: 0.85, desert_trail: 0.7,
      mountain_trail: 0.5, quay: 1, lake_ferry: 'boat' },
    noCross: ['stepping_stones'],
  },
  cart: {
    label: 'Cart', kmh: 4, climb: 300, descent: 900, offroadKmh: 2,
    kinds: { kings_road: 1, major_road: 1, minor_road: 0.9, quay: 1, lake_ferry: 'boat' },
    noCross: ['stepping_stones', 'footbridge'],
  },
  ship: {
    label: 'Ship', kmh: 4.8, climb: 600, descent: 1500, offroadKmh: 3,
    kinds: { kings_road: 1, major_road: 1, minor_road: 1, footpath: 0.95, lakeside_walk: 0.95, desert_trail: 0.8,
      mountain_trail: 0.75, summit_trail: 0.65, quay: 1, lake_ferry: 'boat', river_boat: 'boat', sea_lane: 'boat' },
    noCross: [],
    preferBoats: 0.6, // ship mode favours the water: boat time counts for less when choosing the route
  },
};

const CROSSING_HOURS = { ford: 0.1, stepping_stones: 0.1, ferry_crossing: 0.5 };
const TROLL_CATCHMENT_KM2 = 100; // bridges over rivers this big have a troll
const KRAKEN_LANE_M = 45000; // long open-sea lanes: kraken activity
const KRAKEN_HOURS = 2;
const AVOID_PENALTY_H = 12; // how hard "avoid trolls / tolls" pushes the search away

const ROAD_NAMES = {
  kings_road: "the King's Road", major_road: 'the road', minor_road: 'the lane', footpath: 'the footpath',
  lakeside_walk: 'the lakeside walk', desert_trail: 'the desert trail', mountain_trail: 'the mountain trail',
  summit_trail: 'the summit trail', quay: 'the quay', ...Object.fromEntries(Object.entries(BOATS).map(([k, b]) => [k, b.label])),
};

const ARRIVALS = {
  foot: (b) => `You have arrived in ${b}. Probably.`,
  horse: (b) => `You have arrived in ${b}. Your horse has opinions.`,
  cart: (b) => `You have arrived in ${b} with most of your load.`,
  ship: (b) => `You have arrived in ${b}, slightly damp.`,
};

const INK = '#3b2a1a', RED = '#a8361f', PARCHMENT = '#ecdcb6', ALT = '#c98a74'; // ALT: the faint other route

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------
const R = 6378137;
const groundM = (a, b) => {
  const lat = ((a[1] + b[1]) / 2) * Math.PI / 180;
  return Math.hypot(((b[0] - a[0]) * Math.PI / 180) * Math.cos(lat) * R, ((b[1] - a[1]) * Math.PI / 180) * R);
};
const bearingWord = (a, b) => {
  const ang = (Math.atan2(b[0] - a[0], b[1] - a[1]) * 180) / Math.PI;
  return ['north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west'][
    ((Math.round(ang / 45) % 8) + 8) % 8];
};
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function formatLeagues(m) {
  const l = m / LEAGUE_M;
  if (l < 0.25) return 'a stone’s throw';
  if (l >= 10) return `${Math.round(l)} leagues`;
  const halves = Math.round(l * 2);
  const whole = Math.floor(halves / 2);
  const txt = `${whole || ''}${halves % 2 ? '½' : ''}`;
  return `${txt} league${halves === 2 ? '' : 's'}`;
}

export function formatHours(h) {
  if (h < 1) return `${Math.max(5, Math.round((h * 60) / 5) * 5)} min`;
  const days = Math.floor(h / 24);
  const hours = Math.round(h - days * 24);
  if (!days) return `${hours} h`;
  return `${days} day${days > 1 ? 's' : ''}${hours ? ` ${hours} h` : ''}`;
}

/** A tiny binary heap for the route search. */
class Heap {
  constructor() { this.a = []; }
  push(k, v) {
    const a = this.a; a.push([k, v]);
    let i = a.length - 1;
    while (i > 0) { const p = (i - 1) >> 1; if (a[p][0] <= a[i][0]) break; [a[p], a[i]] = [a[i], a[p]]; i = p; }
  }
  pop() {
    const a = this.a, top = a[0], last = a.pop();
    if (a.length) {
      a[0] = last;
      let i = 0;
      for (;;) {
        const l = 2 * i + 1, r = l + 1;
        let m = i;
        if (l < a.length && a[l][0] < a[m][0]) m = l;
        if (r < a.length && a[r][0] < a[m][0]) m = r;
        if (m === i) break;
        [a[m], a[i]] = [a[i], a[m]]; i = m;
      }
    }
    return top;
  }
  get size() { return this.a.length; }
}

// ---------------------------------------------------------------------------
// The route graph and search
// ---------------------------------------------------------------------------
export class RouteGraph {
  constructor(data) {
    this.nodes = data.nodes;
    this.edges = data.edges;
    this.coords = data.coords;
    this.places = data.places;
    this.adj = this.nodes.map(() => []);
    this.edges.forEach((e, i) => {
      this.adj[e.a].push({ e: i, to: e.b, fwd: true });
      this.adj[e.b].push({ e: i, to: e.a, fwd: false });
    });
    // the main connected network (snapping only to it)
    const comp = new Int32Array(this.nodes.length).fill(-1);
    let best = -1, bestSize = 0, id = 0;
    this.nodes.forEach((n, s) => {
      if (!n || comp[s] >= 0 || !this.adj[s].length) return;
      let size = 0;
      const stack = [s];
      comp[s] = id;
      while (stack.length) {
        const m = stack.pop(); size++;
        for (const { to } of this.adj[m]) if (comp[to] < 0) { comp[to] = id; stack.push(to); }
      }
      if (size > bestSize) { bestSize = size; best = id; }
      id++;
    });
    this.inMain = (n) => comp[n] === best;
    this.placeByName = new Map(this.places.map((p) => [p.name.toLowerCase(), p]));
  }

  edgeGeometry(i, fwd = true) {
    const [s, n] = this.edges[i].s;
    const pts = [];
    for (let j = s; j < s + n; j++) pts.push([this.coords[2 * j], this.coords[2 * j + 1]]);
    return fwd ? pts : pts.reverse();
  }

  usable(mode, e) {
    const k = MODES[mode].kinds[e.k];
    if (!k) return false;
    if (e.x && e.x.some(([kind]) => MODES[mode].noCross.includes(kind))) return false;
    return true;
  }

  /** Travel hours along one link in one direction, plus what happens on it. */
  legHours(mode, e, fwd) {
    const M = MODES[mode];
    const k = M.kinds[e.k];
    const km = e.m / 1000;
    const boat = k === 'boat';
    let h;
    if (boat) {
      h = km / BOATS[e.k].kmh + (BOATS[e.k].wait || 0);
      if (e.k === 'sea_lane' && e.m >= KRAKEN_LANE_M) h += KRAKEN_HOURS;
    } else {
      const up = fwd ? e.up : e.dn, down = fwd ? e.dn : e.up;
      h = km / (M.kmh * k) + up / M.climb + down / M.descent;
      if (e.k === 'quay') h += 0.5; // waiting at the quay for a boat
    }
    for (const [kind] of e.x || []) h += CROSSING_HOURS[kind] || 0;
    return { h, boat };
  }

  isTroll(e) { return (e.x || []).some(([k, c]) => (k === 'bridge' || k === 'footbridge') && c >= TROLL_CATCHMENT_KM2); }
  isToll(e) { return (e.x || []).some(([k]) => k === 'bridge') && (e.k === 'kings_road' || e.k === 'major_road'); }

  /** Nearest junction on the main network that this mode can leave from. */
  snap(lngLat, mode) {
    let best = null, bestD = Infinity;
    this.nodes.forEach((n, i) => {
      if (!n || !this.inMain(i)) return;
      if (!this.adj[i].some(({ e }) => this.usable(mode, this.edges[e]))) return;
      const d = groundM(lngLat, n);
      if (d < bestD) { bestD = d; best = i; }
    });
    return best === null ? null : { node: best, m: bestD };
  }

  nearestPlace(lngLat, maxM = Infinity) {
    let best = null, bestD = Infinity;
    for (const p of this.places) {
      const d = groundM(lngLat, [p.lng, p.lat]);
      if (d < bestD) { bestD = d; best = p; }
    }
    return bestD <= maxM ? best : null;
  }

  /** Dijkstra from a to b. extra(edgeIndex) can add search-only cost. */
  search(mode, a, b, { avoidTrolls = false, avoidTolls = false, extra = null } = {}) {
    const dist = new Float64Array(this.nodes.length).fill(Infinity);
    const prev = new Array(this.nodes.length);
    const heap = new Heap();
    dist[a] = 0;
    heap.push(0, a);
    const prefer = MODES[mode].preferBoats || 1;
    while (heap.size) {
      const [d, n] = heap.pop();
      if (n === b) break;
      if (d > dist[n]) continue;
      for (const { e, to, fwd } of this.adj[n]) {
        const edge = this.edges[e];
        if (!this.usable(mode, edge)) continue;
        const { h, boat } = this.legHours(mode, edge, fwd);
        let cost = boat ? h * prefer : h;
        if (avoidTrolls && this.isTroll(edge)) cost += AVOID_PENALTY_H;
        if (avoidTolls && this.isToll(edge)) cost += AVOID_PENALTY_H;
        if (extra) cost += extra(e, h);
        const nd = d + cost;
        if (nd < dist[to]) { dist[to] = nd; prev[to] = { n, e, fwd }; heap.push(nd, to); }
      }
    }
    if (!Number.isFinite(dist[b])) return null;
    const legs = [];
    for (let n = b; n !== a; n = prev[n].n) legs.push({ e: prev[n].e, fwd: prev[n].fwd });
    return legs.reverse();
  }
}

// ---------------------------------------------------------------------------
// A journey: route + travel-day timeline + steps
// ---------------------------------------------------------------------------
export function planJourney(G, mode, A, B, opts) {
  const sa = G.snap(A.lngLat, mode), sb = G.snap(B.lngLat, mode);
  if (!sa || !sb) return null;
  const legs = sa.node === sb.node ? [] : G.search(mode, sa.node, sb.node, opts);
  if (!legs) return null;
  return describe(G, mode, A, B, sa, sb, legs);
}

function describe(G, mode, A, B, sa, sb, legs) {
  const M = MODES[mode];
  // timeline pieces: [hours, isBoat, metres, edge or null, geometry]
  const pieces = [];
  const offroad = (from, to, m) => {
    const real = m * 1.25;
    return { h: real / 1000 / M.offroadKmh, boat: false, m: real, edge: null, geom: [from, to] };
  };
  if (sa.m > 25) pieces.push(offroad(A.lngLat, G.nodes[sa.node], sa.m));
  for (const { e, fwd } of legs) {
    const edge = G.edges[e];
    const { h, boat } = G.legHours(mode, edge, fwd);
    pieces.push({ h, boat, m: edge.m, edge, e, fwd, geom: G.edgeGeometry(e, fwd) });
  }
  if (sb.m > 25) pieces.push(offroad(G.nodes[sb.node], B.lngLat, sb.m));

  // days and nights: land travel stops after HOURS_PER_DAY; boats keep going
  let elapsed = 0, dayUsed = 0, nights = 0, travel = 0, metres = 0;
  const nightsAt = []; // [piece index, fraction along it]
  pieces.forEach((p, i) => {
    travel += p.h; metres += p.m;
    if (p.boat) { elapsed += p.h; return; }
    let left = p.h, done = 0;
    while (dayUsed + left > HOURS_PER_DAY + 0.25) {
      const use = HOURS_PER_DAY - dayUsed;
      elapsed += use; left -= use; done += use;
      nightsAt.push([i, p.h ? done / p.h : 1]);
      elapsed += 24 - HOURS_PER_DAY; nights++; dayUsed = 0;
    }
    elapsed += left; dayUsed += left;
  });

  const pointAt = (piece, f) => {
    const g = piece.geom;
    const total = g.slice(1).reduce((s, q, j) => s + groundM(g[j], q), 0);
    let want = total * f;
    for (let j = 0; j < g.length - 1; j++) {
      const d = groundM(g[j], g[j + 1]);
      if (want <= d) { const t = d ? want / d : 0; return [g[j][0] + (g[j + 1][0] - g[j][0]) * t, g[j][1] + (g[j + 1][1] - g[j][1]) * t]; }
      want -= d;
    }
    return g[g.length - 1];
  };

  // steps
  const steps = [];
  let cur = null;
  const flush = () => { if (cur) steps.push(cur); cur = null; };
  let tolls = 0, trolls = 0, fords = 0, kraken = false, mountain = false;
  let lastKind = null; // kind of the last stretch of travel, across bridges and nights
  pieces.forEach((p, i) => {
    const kind = p.edge ? p.edge.k : 'offroad';
    if (kind === 'mountain_trail' || kind === 'summit_trail') mountain = true;
    const label = kind === 'offroad' ? 'across country' : ROAD_NAMES[kind];
    if (!cur || cur.kind !== kind) {
      flush();
      let text;
      if (kind === 'offroad') text = `Strike out ${bearingWord(p.geom[0], p.geom[p.geom.length - 1])} across country`;
      else if (kind === 'quay') text = BOATS[lastKind] ? 'Step ashore' : 'Walk down to the quay';
      else if (kind === 'sea_lane') {
        const port = G.nearestPlace(p.geom[0], 3000);
        const fare = port?.port === '2:1' ? '2 of one thing' : '3 of anything';
        text = `Board a ship${port ? ` at ${port.name}` : ''}${port?.port ? ` (${port.port} port): trade ${fare} for passage` : ''}. Do not feed the kraken.`;
      } else if (kind === 'river_boat') text = 'Take the river boat';
      else if (kind === 'lake_ferry') text = 'Take the lake ferry across';
      else if (!steps.length) text = `Head ${bearingWord(p.geom[0], p.geom[Math.min(3, p.geom.length - 1)])} on ${label}`;
      else if (kind === lastKind) text = `Continue on ${label}`;
      else text = `Join ${label}`;
      cur = { kind, text, m: 0, dot: 'mid' };
    }
    lastKind = kind;
    cur.m += p.m;
    for (const [x, catchment] of p.edge?.x || []) {
      const troll = (x === 'bridge' || x === 'footbridge') && catchment >= TROLL_CATCHMENT_KM2;
      const toll = x === 'bridge' && (kind === 'kings_road' || kind === 'major_road');
      let t = null;
      if (x === 'bridge') t = `Cross the river by bridge${toll ? ' (toll: 1 brick)' : ''}${troll ? '. A troll lives under it.' : ''}`;
      else if (x === 'footbridge') t = `Cross the footbridge${troll ? '. Pay the troll in compliments.' : ''}`;
      else if (x === 'ford') t = mode === 'cart' ? 'Ford the river: the wheels will get wet' : 'Ford the river';
      else if (x === 'stepping_stones') t = 'Hop across the stepping stones. Mind your boots.';
      else if (x === 'ferry_crossing') t = 'Wait for the ferryman, then cross';
      if (toll) tolls++;
      if (troll) trolls++;
      if (x === 'ford') fords++;
      if (t) { flush(); steps.push({ kind: 'event', text: t, m: 0, dot: 'mid' }); }
    }
    if (kind === 'sea_lane' && p.edge.m >= KRAKEN_LANE_M) kraken = true;
    for (const [pi, f] of nightsAt.filter(([pi]) => pi === i)) {
      flush();
      const at = pointAt(pieces[pi], f);
      const inn = G.nearestPlace(at, 4000);
      steps.push({ kind: 'night', text: inn ? `Rest the night at an inn in ${inn.name}` : 'Make camp for the night', m: 0, dot: 'night' });
    }
  });
  flush();
  if (steps.length) steps[0].dot = 'start';
  steps.push({ kind: 'arrive', text: ARRIVALS[mode](B.name), m: 0, dot: 'end' });

  // headline extras, Hexle-style
  let badge = null, warn = false;
  if (kraken) { badge = `Kraken activity: +${KRAKEN_HOURS} h`; warn = true; }
  else if (trolls) { badge = `${trolls} troll bridge${trolls > 1 ? 's' : ''} on the way`; warn = true; }
  else if (tolls) badge = `Toll: ${tolls} brick${tolls > 1 ? 's' : ''}`;
  else if (fords && mode === 'cart') badge = 'Ford: the wheels will get wet';
  const usesSea = pieces.some((p) => p.edge?.k === 'sea_lane');
  const note = usesSea ? 'Ships sail on through the night'
    : mountain ? 'Uphill both ways. Bring rope.'
      : mode === 'cart' ? 'Roads only. Wagons hate mountains.'
        : mode === 'horse' ? 'Horse not included'
          : 'The usual bandits';

  const mainRoad = (() => {
    const byKind = {};
    for (const p of pieces) if (p.edge) byKind[p.edge.k] = (byKind[p.edge.k] || 0) + p.m;
    const top = Object.entries(byKind).sort((a, b) => b[1] - a[1])[0];
    return top ? ROAD_NAMES[top[0]] : 'open country';
  })();

  return {
    mode, A, B, pieces, steps, elapsed, travel, nights, metres, badge, warn, note,
    via: `${formatLeagues(metres)} · via ${mainRoad}`,
    edgeSet: new Set(legs.map((l) => l.e)),
    labelAt: (() => {
      const all = pieces.flatMap((p) => p.geom);
      return all[Math.floor(all.length / 2)] || A.lngLat;
    })(),
  };
}

// ---------------------------------------------------------------------------
// The card (a torn scrap of paper) and the compass button
// ---------------------------------------------------------------------------
function tornPath(seed, inset = 0) {
  let s = seed;
  const rnd = () => { s = (s * 16807) % 2147483647; return s / 2147483647; };
  const pts = [];
  const side = (n, f) => { for (let i = 0; i < n; i++) pts.push(f(i / n, rnd() * (rnd() < 0.12 ? 2.2 : 1))); };
  const lo = inset, hi = 100 - inset, w = hi - lo;
  side(34, (t, j) => [lo + t * w, lo + j * 1.1]);
  side(40, (t, j) => [hi - j * 1.4, lo + t * w]);
  side(34, (t, j) => [hi - t * w, hi - j * 1.1]);
  side(40, (t, j) => [lo + j * 1.4, hi - t * w]);
  return `M${pts.map(([x, y]) => `${x.toFixed(2)} ${y.toFixed(2)}`).join(' L')} Z`;
}

const COMPASS_SVG = `<svg width="56" height="60" viewBox="0 0 64 68" aria-hidden="true">
<circle cx="32" cy="7" r="5" fill="none" stroke="#8a6420" stroke-width="3"/>
<polygon points="32,11 55.4,24.5 55.4,51.5 32,65 8.6,51.5 8.6,24.5" fill="#c9962f" stroke="#6b4a12" stroke-width="2.5"/>
<polygon points="32,14.5 52.3,26.2 52.3,49.8 32,61.5 11.7,49.8 11.7,26.2" fill="none" stroke="#e8c46a" stroke-width="1"/>
<g stroke="#f4e7c5" stroke-width="1">
<polygon points="32,38 32,17 50.2,27.5" fill="#e3c15a"/><polygon points="32,38 50.2,27.5 50.2,48.5" fill="#4f7a3a"/>
<polygon points="32,38 50.2,48.5 32,59" fill="#9cc160"/><polygon points="32,38 32,59 13.8,48.5" fill="#c0643a"/>
<polygon points="32,38 13.8,48.5 13.8,27.5" fill="#8a8a86"/><polygon points="32,38 13.8,27.5 32,17" fill="#e6d3a3"/>
</g>
<circle cx="32" cy="38" r="9" fill="#f4e7c5" stroke="#6b4a12" stroke-width="1.5"/>
<polygon points="32,18 35.5,38 28.5,38" fill="#a8361f" stroke="#3b2a1a" stroke-width="0.8"/>
<polygon points="32,58 35.5,38 28.5,38" fill="#3b2a1a"/>
<circle cx="32" cy="38" r="2.4" fill="#e0ac3c" stroke="#6b4a12"/>
</svg>`;

const sealSvg = (letter) => `<svg width="30" height="34" viewBox="0 0 30 34" aria-hidden="true">
<polygon points="15,2 28,9.5 28,24.5 15,32 2,24.5 2,9.5" fill="${RED}" stroke="${INK}" stroke-width="2.5"/>
<text x="15" y="21.5" text-anchor="middle" font-family="IM Fell English, Georgia, serif" font-size="15" fill="#fbeedd">${letter}</text></svg>`;

class CompassControl {
  constructor(onClick) { this.onClick = onClick; }
  onAdd() {
    const el = document.createElement('div');
    el.className = 'maplibregl-ctrl journey-compass-ctrl';
    el.innerHTML = `<button type="button" class="journey-compass" aria-label="Plan a journey" aria-expanded="false" title="Plan a journey">${COMPASS_SVG}</button>`;
    this.button = el.querySelector('button');
    this.button.addEventListener('click', () => this.onClick());
    this.el = el;
    return el;
  }
  onRemove() { this.el.remove(); }
}

// ---------------------------------------------------------------------------
// Public entry point
// ---------------------------------------------------------------------------
export async function addCatanDirections(map, opts = {}) {
  const { maplibregl = globalThis.maplibregl, url = 'tiles/routing.json', position = 'bottom-left', loadFonts = true } = opts;
  const data = await fetch(url).then((r) => {
    if (!r.ok) throw new Error(`${url} not found: run \`make routing\``);
    return r.json();
  });
  const G = new RouteGraph(data);

  if (loadFonts && !document.getElementById('journey-fonts')) {
    const link = document.createElement('link');
    link.id = 'journey-fonts';
    link.rel = 'stylesheet';
    link.href = 'https://fonts.googleapis.com/css2?family=IM+Fell+English:ital@0;1&display=swap';
    document.head.appendChild(link);
  }

  const state = { open: false, mode: 'foot', A: null, B: null, avoidTrolls: true, avoidTolls: false,
    journey: null, alt: null, showSteps: false, showAlt: false, useAlt: false, message: '' };

  // --- map layers: the inked route -------------------------------------------
  const empty = { type: 'FeatureCollection', features: [] };
  map.addSource('journey', { type: 'geojson', data: empty });
  // under the paper border, whichever name the furniture's sheet layer has
  const before = opts.beforeId ?? ['catan-sheet', 'catania-sheet'].find((id) => map.getLayer(id));
  // the other route: drawn first (underneath), lighter, on a soft halo
  const isAlt = ['==', ['get', 'which'], 'alt'];
  const isMain = ['==', ['get', 'which'], 'main'];
  map.addLayer({ id: 'journey-alt-halo', type: 'line', source: 'journey', filter: isAlt,
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': PARCHMENT, 'line-opacity': 0.55, 'line-blur': 2,
      'line-width': ['interpolate', ['linear'], ['zoom'], 7, 8, 14, 16] } }, before);
  map.addLayer({ id: 'journey-alt-line', type: 'line', source: 'journey', filter: isAlt,
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': ALT, 'line-opacity': 0.9, 'line-width': ['interpolate', ['linear'], ['zoom'], 7, 2.5, 14, 5],
      'line-dasharray': [2.5, 1.5] } }, before);
  map.addLayer({ id: 'journey-alt-hit', type: 'line', source: 'journey', filter: isAlt,
    paint: { 'line-color': ALT, 'line-opacity': 0, 'line-width': 18 } }, before); // invisible, wide: easy to click
  map.addLayer({ id: 'journey-casing', type: 'line', source: 'journey', filter: ['all', isMain, ['==', ['get', 'part'], 'road']],
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': PARCHMENT, 'line-opacity': 0.75, 'line-width': ['interpolate', ['linear'], ['zoom'], 7, 6, 14, 12] } }, before);
  map.addLayer({ id: 'journey-line', type: 'line', source: 'journey', filter: ['all', isMain, ['==', ['get', 'part'], 'road']],
    layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: { 'line-color': RED, 'line-width': ['interpolate', ['linear'], ['zoom'], 7, 3, 14, 6], 'line-dasharray': [2.5, 1.5] } }, before);
  map.addLayer({ id: 'journey-offroad', type: 'line', source: 'journey', filter: ['all', isMain, ['==', ['get', 'part'], 'offroad']],
    layout: { 'line-cap': 'round' },
    paint: { 'line-color': RED, 'line-width': ['interpolate', ['linear'], ['zoom'], 7, 2, 14, 4], 'line-dasharray': [0.1, 2] } }, before);

  const mk = (letter) => {
    const el = document.createElement('div');
    el.className = 'journey-seal';
    el.innerHTML = sealSvg(letter);
    return new maplibregl.Marker({ element: el, anchor: 'center' });
  };
  const seals = { A: mk('A'), B: mk('B') };
  const tagEl = document.createElement('div');
  tagEl.className = 'journey-tag';
  const tag = new maplibregl.Marker({ element: tagEl, anchor: 'left', offset: [14, 0] });
  const altTagEl = document.createElement('div');
  altTagEl.className = 'journey-tag alt';
  const altTag = new maplibregl.Marker({ element: altTagEl, anchor: 'right', offset: [-14, 0] });

  // --- the card -------------------------------------------------------------
  const container = map.getContainer();
  const card = document.createElement('section');
  card.className = 'journey-card';
  card.setAttribute('aria-label', 'Plan a journey');
  card.hidden = true;
  container.appendChild(card);

  const compass = new CompassControl(() => setOpen(!state.open));
  map.addControl(compass, position);

  const placeOptions = [...G.places].sort((a, b) => a.name.localeCompare(b.name))
    .map((p) => `<option value="${esc(p.name)}"></option>`).join('');

  function current() { return state.useAlt && state.alt ? state.alt : state.journey; }
  function other() { return state.alt ? (state.useAlt ? state.journey : state.alt) : null; }

  function recompute() {
    state.journey = state.alt = null;
    state.useAlt = false;
    state.message = '';
    if (state.A && state.B) {
      const opts2 = { avoidTrolls: state.avoidTrolls, avoidTolls: state.avoidTolls };
      const j = planJourney(G, state.mode, state.A, state.B, opts2);
      if (!j) state.message = 'No way through for this mode. Try another way of travelling.';
      else {
        state.journey = j;
        // another route: make the first one's links dearer and search again
        const alt = planJourney(G, state.mode, state.A, state.B,
          { ...opts2, extra: (e, h) => (j.edgeSet.has(e) ? h * 0.8 + 0.3 : 0) });
        const overlap = alt ? [...alt.edgeSet].filter((e) => j.edgeSet.has(e)).length / Math.max(1, alt.edgeSet.size) : 1;
        if (alt && overlap < 0.75 && alt.elapsed < j.elapsed * 2.5) state.alt = alt;
      }
    }
    draw();
    render();
  }

  function draw() {
    const j = current();
    for (const k of ['A', 'B']) {
      if (state[k]) seals[k].setLngLat(state[k].lngLat).addTo(map); else seals[k].remove();
    }
    if (!j) { map.getSource('journey').setData(empty); tag.remove(); altTag.remove(); return; }
    const o = other();
    const lines = (r, which) => r.pieces.map((p) => ({ type: 'Feature',
      properties: { part: p.edge ? 'road' : 'offroad', which },
      geometry: { type: 'LineString', coordinates: p.geom } }));
    map.getSource('journey').setData({
      type: 'FeatureCollection',
      features: [...(o ? lines(o, 'alt') : []), ...lines(j, 'main')],
    });
    // each time label sits on the stretch where its route parts company with the other
    const ownMid = (r, vs) => {
      const own = r.pieces.filter((p) => p.edge && !vs.edgeSet.has(p.e)).flatMap((p) => p.geom);
      return own[Math.floor(own.length / 2)] || r.labelAt;
    };
    tagEl.textContent = formatHours(j.elapsed);
    tag.setLngLat(o ? ownMid(j, o) : j.labelAt).addTo(map);
    if (o) {
      altTagEl.textContent = formatHours(o.elapsed);
      altTag.setLngLat(ownMid(o, j)).addTo(map);
    } else altTag.remove();
    setPencil(!state.open);
  }

  function setPencil(on) {
    // closed: a pencil line (graphite on a light casing) instead of red ink
    map.setPaintProperty('journey-line', 'line-color', on ? '#4a3d30' : RED);
    map.setPaintProperty('journey-offroad', 'line-color', on ? '#4a3d30' : RED);
    map.setPaintProperty('journey-line', 'line-opacity', on ? 0.8 : 1);
    map.setPaintProperty('journey-casing', 'line-opacity', on ? 0.45 : 0.75);
    tagEl.classList.toggle('pencil', on);
    // only the chosen route stays pencilled in; the other one goes when the card closes
    for (const id of ['journey-alt-halo', 'journey-alt-line', 'journey-alt-hit']) {
      map.setLayoutProperty(id, 'visibility', on ? 'none' : 'visible');
    }
    altTagEl.style.display = on ? 'none' : '';
  }

  function placeName(lngLat) {
    const near = G.nearestPlace(lngLat, 2500);
    if (near) return { name: near.name, lngLat: [near.lng, near.lat] };
    const far = G.nearestPlace(lngLat);
    return { name: far ? `the wilds near ${far.name}` : 'the wilds', lngLat };
  }

  function setPoint(which, lngLat) {
    state[which] = placeName(lngLat);
    recompute();
  }

  function setOpen(open) {
    state.open = open;
    card.hidden = !open;
    compass.button.setAttribute('aria-expanded', String(open));
    container.classList.toggle('journey-picking', open);
    if (open) placeCard();
    setPencil(!open);
    render();
    if (open) card.querySelector('input')?.focus({ preventScroll: true });
  }

  function placeCard() {
    if (window.innerWidth < 640) { card.style.left = ''; return; }
    // just right of the whole bottom-left control column (compass, music, zoom)
    const c = container.getBoundingClientRect();
    const col = compass.el.parentElement.getBoundingClientRect();
    card.style.left = `${Math.round(col.right - c.left + 12)}px`;
  }
  window.addEventListener('resize', () => state.open && placeCard());

  // clicking the faint other route swaps it with the main one
  const onAlt = (e) => state.open && other() && map.queryRenderedFeatures(e.point, { layers: ['journey-alt-hit'] }).length > 0;
  map.on('mousemove', (e) => container.classList.toggle('journey-alt-hover', onAlt(e)));

  map.on('click', (e) => {
    if (!state.open) return;
    if (onAlt(e)) { state.useAlt = !state.useAlt; draw(); render(); return; }
    const ll = [e.lngLat.lng, e.lngLat.lat];
    if (!state.A || (state.A && state.B)) { state.B = null; setPoint('A', ll); } else setPoint('B', ll);
  });

  function render() {
    if (!state.open) return;
    const j = current();
    const modeBtns = Object.entries(MODES).map(([k, m]) =>
      `<button type="button" class="j-mode${k === state.mode ? ' on' : ''}" data-mode="${k}" aria-pressed="${k === state.mode}">${m.label}</button>`).join('');
    const hint = !state.A ? 'Click the map: first for A, then for B.'
      : !state.B ? 'Now click the map for B.' : 'Click the map again to start a new journey.';
    const summary = j ? `
      <div class="j-route">
        <span class="j-time">${formatHours(j.elapsed)}</span>
        <span class="j-via">${esc(j.via)}</span>
        <span class="j-note">${Math.max(1, Math.round(j.travel))} h on the move${j.nights ? ` · ${j.nights} night${j.nights > 1 ? 's' : ''} on the way` : ''}. ${esc(j.note)}</span>
        ${j.badge ? `<span class="j-badge${j.warn ? ' warn' : ''}">${esc(j.badge)}${
  state.avoidTrolls && /troll/.test(j.badge) ? ': no way round them' : ''}</span>` : ''}
      </div>
      ${other() ? `<p class="j-also">Also drawn faintly: ${formatHours(other().elapsed)}, ${esc(other().via)}. Click it on the map to switch.</p>` : ''}` : state.message ? `<p class="j-msg">${esc(state.message)}</p>` : '';
    const stepsHtml = j && state.showSteps ? `<ol class="j-steps">${j.steps.map((s) =>
      `<li class="dot-${s.dot}"><span>${esc(s.text)}</span>${s.m ? `<span class="j-d">${formatLeagues(s.m)}</span>` : ''}</li>`).join('')}</ol>` : '';
    const altHtml = j && state.showAlt ? `<div class="j-alts">${[state.journey, state.alt].filter(Boolean).map((r, i) =>
      `<button type="button" class="j-alt${r === j ? ' on' : ''}" data-alt="${i}"><b>${formatHours(r.elapsed)}</b> ${esc(r.via)}</button>`).join('')
      }${state.alt ? '' : '<span class="j-note">No sensible other way. The bandits made sure of it.</span>'}</div>` : '';
    card.innerHTML = `
      <svg class="j-paper" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        <path d="${RIM}" fill="#000" opacity="0.28" transform="translate(1.2 1.2)"/><path d="${RIM}" fill="#b89b6a"/><path d="${FACE}" fill="#efe1bd"/>
      </svg>
      <div class="j-body">
        <div class="j-head"><span class="j-title">Plan a journey</span>
          <button type="button" class="j-close" aria-label="Close">✕</button></div>
        <p class="j-hint">${hint}</p>
        <label class="j-field">A <input list="journey-places" data-pt="A" value="${esc(state.A?.name || '')}" placeholder="Click the map or type a place"></label>
        <label class="j-field">B <input list="journey-places" data-pt="B" value="${esc(state.B?.name || '')}" placeholder="Click the map or type a place"></label>
        <datalist id="journey-places">${placeOptions}</datalist>
        <div class="j-modes" role="group" aria-label="How you travel">${modeBtns}</div>
        ${summary}
        <div class="j-pills">
          <button type="button" class="j-pill${state.avoidTrolls ? ' on' : ''}" data-toggle="avoidTrolls" aria-pressed="${state.avoidTrolls}">Avoid trolls</button>
          <button type="button" class="j-pill${state.avoidTolls ? ' on' : ''}" data-toggle="avoidTolls" aria-pressed="${state.avoidTolls}">Avoid tolls</button>
        </div>
        <div class="j-links">
          <button type="button" data-act="steps" ${j ? '' : 'disabled'}>Steps ${state.showSteps ? '▴' : '▾'}</button>
          <button type="button" data-act="alts" ${j ? '' : 'disabled'}>Other routes ${state.showAlt ? '▴' : '▾'}</button>
          <button type="button" data-act="clear" class="j-clear">Clear route</button>
        </div>
        ${altHtml}${stepsHtml}
      </div>`;
  }

  card.addEventListener('click', (ev) => {
    const t = ev.target.closest('button');
    if (!t) return;
    if (t.classList.contains('j-close')) return setOpen(false);
    if (t.dataset.mode) { state.mode = t.dataset.mode; return recompute(); }
    if (t.dataset.toggle) { state[t.dataset.toggle] = !state[t.dataset.toggle]; return recompute(); }
    if (t.dataset.alt) { state.useAlt = t.dataset.alt === '1'; draw(); return render(); }
    if (t.dataset.act === 'steps') { state.showSteps = !state.showSteps; return render(); }
    if (t.dataset.act === 'alts') { state.showAlt = !state.showAlt; return render(); }
    if (t.dataset.act === 'clear') { state.A = state.B = null; return recompute(); }
  });
  card.addEventListener('change', (ev) => {
    const input = ev.target.closest('input[data-pt]');
    if (!input) return;
    const p = G.placeByName.get(input.value.trim().toLowerCase());
    if (!p) { input.setCustomValidity('Pick a place from the list'); input.reportValidity(); return; }
    input.setCustomValidity('');
    state[input.dataset.pt] = { name: p.name, lngLat: [p.lng, p.lat] };
    recompute();
  });
  card.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') setOpen(false); });

  return {
    graph: G,
    isPicking: () => state.open,
    open: () => setOpen(true),
    close: () => setOpen(false),
    /** Plan between two named places, e.g. plan('Holdale', 'Brackford', 'horse') */
    plan(a, b, mode = state.mode) {
      const pa = G.placeByName.get(a.toLowerCase()), pb = G.placeByName.get(b.toLowerCase());
      if (!pa || !pb) throw new Error('Unknown place');
      state.mode = mode;
      state.A = { name: pa.name, lngLat: [pa.lng, pa.lat] };
      state.B = { name: pb.name, lngLat: [pb.lng, pb.lat] };
      recompute();
      return current();
    },
  };
}

const RIM = tornPath(21);
const FACE = tornPath(22, 0.7);
