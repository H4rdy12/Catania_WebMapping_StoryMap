# Catan: design principles and rulesets

This document is the single reference for how the Catan world is generated, styled and served. It covers the principles every layer follows, then the rules for each system: terrain, coast, settlements, transport, forests, pastures, map furniture and labels.

The default settings live in code: the `DEFAULTS` dictionaries in `pipeline/worldgen/*.py`, plus `config/world.yml` and `config/settlements.yml`. Any of them can be overridden in the config without touching code. The figures below are for the default world (`seed: 42`).

---

## Contents

1. [Design principles](#1-design-principles)
2. [Pipeline and build order](#2-pipeline-and-build-order)
3. [Terrain](#3-terrain)
4. [Coastline](#4-coastline)
5. [Factions, settlements and cities](#5-factions-settlements-and-cities)
6. [Transport network](#6-transport-network)
7. [Forests and woodlands](#7-forests-and-woodlands)
8. [Pastures (sheep country)](#8-pastures-sheep-country)
9. [Farmland (wheat country)](#9-farmland-wheat-country)
10. [Brick country (hills)](#10-brick-country-hills)
11. [Map furniture and visual language](#11-map-furniture-and-visual-language)
12. [Place names and labels](#12-place-names-and-labels)
13. [Zoom plan](#13-zoom-plan)
14. [Layer order](#14-layer-order)
15. [Hosting](#15-hosting)
16. [Status and roadmap](#16-status-and-roadmap)

---

## 1. Design principles

### Generation

1. **The Catan board is a hidden plan.** The 19-hex board decides where each terrain, resource and port goes. Everything visible (coast, regions, rivers, towns) is generated from it, so no straight hex edge shows on the map.
2. **One master, many zooms, like satellite imagery.** Each dataset has one master at its finest resolution. Coarser zooms are made by averaging it down, so broad landforms dominate when zoomed out and detail appears as you zoom in. Each master's resolution:

   | Dataset | Master resolution |
   |---|---|
   | World | 50 m |
   | Height map | 5 m |
   | Coastline | 1 m |
   | Forest and land cover | 5 m |

3. **Decide coarse, then add detail.** Big decisions are made once on the 50 m world, and the high-resolution steps build them in rather than re-deciding them:
   - where rivers run, where towns sit, where ports are;
   - which land is forest or walled pasture.
4. **Seamless by construction.** High-resolution layers are built in independent blocks, in parallel, with overlapping margins. Every input is a world-wide field or a vector, never a per-block guess. Every block builder has a test proving that one block equals the same area built as two halves.
5. **Deterministic.** Everything comes from the world seed plus fixed offsets per system. The same seed and config always give the same world.
6. **Rules in config, maths in code.** Every threshold, share, buffer and colour is a named default that can be overridden in `config/world.yml`. The code holds no unexplained numbers.
7. **Each layer is optional.** A layer is built by its own `make` target. The map adds a layer only if its PMTiles archive exists, so the site works at every stage of a build.

### Look and feel

8. **A rustic printed antique chart.** The island is the hero, and everything else is quiet framing. Every decorative element is built from hexagons.
9. **Everything is printed on the paper.** The border, title, compass, scale bar and sea creatures live in map space and pan and zoom with the map. Nothing is pinned to the screen.
10. **Contrast rises with zoom.** At low zoom, layers are faint tints that only hint at what's there. Texture, edges and small features (walls, crowns, sheep) appear as you zoom in.
11. **One palette.** The relief, markers, title hexes and land cover share the same terrain colours.

### Data and serving

12. **Geometry is generated, names are authored.** The pipeline owns the shapes and people own the names. The two are joined by stable IDs, never by copying coordinates.
13. **Build, don't serve.** The browser only reads static files (PMTiles on R2, the site on Pages). No database or tile server runs.
14. **Secrets never ship to players.** DM-only places are left out of the player tiles, not hidden with a style filter.

---

## 2. Pipeline and build order

```
make data      build_world.py       50 m world: board, height map, regions, rivers, lakes,
                                    coast, settlements, roads, ports      → data/world/, data/terrain/dem.tif
make water     build_water_hd.py    1 m lakes and rivers, depth bands       → data/water/
make dem5      build_dem5.py        5 m height map, in blocks             → data/terrain/dem5.tif
make coast     build_coast_hd.py    1 m coastline, in shore blocks         → data/coast/coastline.geojson
make forest    build_forest.py      forests and woods at 5 m               → data/forest/
make farmland  build_farmland.py    fields, hedges, walls, farmsteads      → data/farmland/, data/farm/
make brick    build_brick.py       quarries, clay pits, brickworks        → data/brick/, data/brickworks/
make carve     carve_brick.py       quarries and pits dug into dem5.tif    → data/terrain/dem5.tif
make pasture   build_pasture.py     walls, barns, huts, fell land cover    → data/pasture/
make tiles     build_tiles.sh       every PMTiles archive                  → web/public/tiles/
make routing   build_routing.py     the journey planner's route graph      → web/public/tiles/routing.json
                                    (also run at the end of build_tiles.sh)
```

Order matters:
- `dem5` and `coast` share the shore field.
- `forest` must run before `farmland`, and `farmland` before `brick` and `pasture`: fields keep out of woods, and the brick sites, pasture walls and sheep keep off the farm patches.
- `carve` runs after `dem5` and `brick`, and before `tiles` so the 5 m relief shows the cuts.
- `scripts/rebuild_all.sh` runs it all in this order: world → dem5 → coast → water → forest → farmland → brick → carve → pasture → tiles.
- `tiles` packs whatever has been built.

Shared machinery in `pipeline/worldgen/detail.py`:
- `Coarse` holds the 50 m fields, sampled bilinear or bicubic with a cached spline.
- Blocks are 2,048 px at 5 m with a 64 px margin.
- Work runs on a `multiprocessing.Pool`.
- Outputs are sparse tiled BigTIFFs with overviews.

---

## 3. Terrain

### 50 m world

- **Rotation:** the island is generated, then rotated a quarter turn to the left (`rotate_quarter_turns: 1`). The rotation uses whole pixels, so there's no resampling. The sheet, edge bands and open-sea labels don't rotate.
- **Regions:** each region is an organic district grown from a board hex and carries its hex's terrain:
  - fields (wheat),
  - forest (wood),
  - pasture (wool),
  - hills (brick),
  - mountains (ore),
  - desert.
- **Mountains:** ridges and valleys come from river erosion (valley carving), not from ridged noise, which looked like crumpled foil under curvature shading.
- **The desert is completely dry:**
  - no rain falls there;
  - rivers that reach it soak into the sand at its edge;
  - there are no streams, lakes, river boats or docks inside it.

### 5 m height map (`detail.py`, `build_dem5.py`)

- **Base:** the 50 m map, enlarged bicubically. It is first softened (σ 0.9 px) away from the shore, so the 50 m pixel steps don't show as a plaid.
- **Landform detail by terrain**, blended across borders over about 300 m:

  | Terrain | Detail |
  |---|---|
  | Mountains | Two-octave soft-ridged crags scaled by slope, plus light scree |
  | Hills | Knolls |
  | Forest | Hummocks |
  | Pasture | Rolling swells, 6 m high at a 650 m scale (rolling fells) |
  | Fields | 1.2 m swell, plus 2.5 m terraces on 3–30 % slopes |
  | Desert | Transverse dunes across a 290° wind, 380 m apart, with crests warped at three scales, plus ripples |

- **Calm ground:** detail is calmed in valley floors, lakes, town footprints and along roads. River channels are cut by Strahler order.
- **Storage:** int16 decimetres, with open sea as nodata.

### Relief rendering

- **Shaded relief** is pre-rendered as an image pyramid with [TerraTexture](https://github.com/H4rdy12/TerraTexture):
  - palette colours plus biome tints;
  - a hillshade soft-light blended with profile and planform curvature.
- **Curvature is calculated for each zoom level**, not averaged up from 5 m. Contrast stretches are set once per level for the whole island, never per tile.
- It is a GIS-style relief map, not a fake satellite image.

---

## 4. Coastline

- **One shore field for every resolution.** The shore field gives the signed distance to the shore in metres (+ on land). It is the same at 1 m and 5 m, so the relief's waterline and the coastline line always agree, and a test checks this. It is made of:
  - a **smooth signed distance** to the 50 m coast, from a softened land mask (height ÷ slope gave a 50 m staircase);
  - **fractal displacement:**
    - rocky stretches get coves, points and a rough edge, down to about 1 m;
    - sandy stretches get long smooth bays.
- **Rockiness comes from the land behind the shore**, varied by noise at a 5 km scale so headlands and bays alternate:

  | Terrain behind | Rockiness |
  |---|---|
  | Mountains | 1.0 |
  | Hills | 0.8 |
  | Forest | 0.45 |
  | Desert | 0.35 |
  | Pasture | 0.2 |
  | Fields | 0.1 |

- **Harbours stay put.** The shore is held still within 300 m of ports and shore-town footprints.
- **Cliffs stay low.** Rocky stretches get bluffs 3–8 m high, easing back over 400 m, because the coast is a low plain.
- **The 1 m line** is traced with contourpy in 1,024 m shore blocks. Specks under 4 m² are dropped, the line is simplified by 0.25 m, and islets under 2 ha appear from z14.
- **Ocean:** full resolution only in a 2 km coastal strip. The open sea stops at z12.

### Lakes and rivers at 1 m

- **Lake shores** are traced at 1 m, the same way as the coast:
  - Each lake has its own field: the 50 m lake outline as a smooth signed distance, pushed in and out by fractal noise.
  - Rockiness comes from the land behind, as for the coast: small coves, points and a rough edge on rocky shores; smooth bays elsewhere.
  - The movement is calmer than the sea's: coves up to about 45 m, a rough edge of about 6 m, bays of about 14 m.
  - The shore is held still within 150 m of river mouths, ferry landings, docks and lakeside towns.
  - It is traced only in 512 m blocks along each shore. Interiors keep the 50 m lake.
- **Rivers** become water shapes at close zoom, not just lines:
  - The 50 m course is smoothed (Chaikin, 3 passes).
  - Half-width by order is 3, 6, 10 or 15 m, the same as the channels cut in the 5 m height map. Within an order it grows a little with catchment.
  - The width swells and narrows by up to 30 % along the river (at a 160 m scale).
  - First-order rivers narrow to a trickle over 400 m at the source.
  - The banks are slightly rough (±0.5 m).
  - The outline is about 1 m accurate.
- **Depth gradient,** like the sea's but lighter and more gradual. Water is drawn as nested depth bands, sorted so deeper water lies on top:

  | Water | Depth rule |
  |---|---|
  | Lakes | Deepest point = 4 m × √(area in km²), between 3 and 30 m. Depth eases in from the shore over about 450 m. There are 19 bands, closest together at the shore so no steps show |
  | Rivers | 5 bands across the river, shallow at the banks and deepest mid-stream: 1.2, 1.8, 2.6 or 3.5 m by order |

  Colours run from `#a8d3e5` (0 m) to `#4a88b0` (30 m). They never get as dark as the open sea.
- **River mouths:** where a river meets a lake, each river band runs on into the lake until the lake there is as deep as that band. So the shallow edges stop at the shore and the deep mid-channel carries furthest, up to 90 m, tapering and fading into the lake's own shading. At the sea, the river water runs on up to 50 m. The bank lines stop at the water's edge.
- **Map:**
  - The water layer takes over from the 50 m lakes at all zooms (z8–16).
  - River shapes come in at z13. The river lines fade out between z13.5 and z15.5.
  - Lake shore lines are drawn from z8, and river bank lines from z14.

---

## 5. Factions, settlements and cities

### Factions

There are six terrain folk: forest, pasture, fields, hills, mountains and desert. Each has at least one city. The story factions map onto them, for example the Woodland Alliance (forest) and the Forge Compact (ore and brick).

### Rules

- **Coverage:**
  - Not every region has a city.
  - Every region has at least 3 settlements, and up to 5 while sites score at least 45 % of that region's best.
  - Every Catan port has a harbour village beside it.
- **Spacing:**
  - Settlements are at least 3.5 km apart and at least 5 km from cities.
  - Cities are at least 14 km apart.
- **Desert towns** are oasis towns that rely on deep wells. Farmland doesn't count in the desert.

### Choosing sites (`worldgen/settlements.py`)

Suitability is scored on a 100 m grid as the product of these factors:
- flat ground across the footprint (about 500 m for a village, 2.5 km for a city);
- fresh water (river or lake; the coast counts for less; otherwise a deep well);
- not on the river bank, because of flooding;
- not too high;
- farmland within 3 km.

Cities also want a sheltered harbour or a big river. Each faction's city goes at the best city site in its regions.

**Ground levelling:** the height map is smoothed under each footprint at 85 % strength, fading out to 1.4× the radius. This keeps the slope but removes bumps.

### What each place contains

This is the brief for the future town-plan generator.

**Settlement:**
- 30–42 homes;
- tavern, church, stables, smithy and doctor;
- a square with a well in the middle;
- a market of 5–8 stalls;
- harbour villages also get a quay, a fish market and a net loft.

**City:**
- 200+ homes, of which 8–22 % are empty or ruined;
- library, university, grand market, cathedral, barracks, town hall and bathhouse;
- 4–8 taverns, 2–4 betting shops and 1–2 distilleries;
- guilds for the local trades, with the faction's own trade first;
- coastal cities also get docks, a shipwright, a lighthouse, a customs house and warehouses.

**City walls, gates and seat of power, by status:**

| Status | Defences | Gates | Seat | Homes | Market stalls |
|---|---|---|---|---|---|
| Capital | Stone curtain wall | 4 | Palace | 320–420 | 40–60 |
| Walled city | Stone wall | 3 | Castle | 240–320 | 25–40 |
| Free town | Timber palisade | 2 | Manor | 200–260 | 20–30 |

### Markers

Markers are drawn on a canvas by `web/src/markers.js`, with no image files:
- **Settlements:** a flat hexagon with a parchment halo.
- **Cities:** a raised hexagon, like a game piece on the board, lit from the north-west, with a soft shadow.
- **The capital:** the same shape with a gold rim.
- **Colours** match the title's terrain hexes:

  | Terrain | Colour |
  |---|---|
  | Fields | `#e3c15a` |
  | Forest | `#4f7a3a` |
  | Pasture | `#9cc160` |
  | Hills | `#c0643a` |
  | Mountains | `#8a8a86` |
  | Desert | `#d9b26a` |

- **Footprints:** 260 m for a settlement, 900–1,300 m for a city.

---

## 6. Transport network

The full write-up is in [`docs/transport-network/README.md`](transport-network/README.md).

| Tier | Class | Connects | Zoom |
|---|---|---|---|
| 1 | King's road | City to city: a minimum spanning tree, plus loops where the detour is more than 1.6× | z6 |
| 2 | Major road | Every settlement to the network | z9 |
| 3 | Minor road | Villages under 9 km apart where the network detour is more than 1.8×; never steeper than 15 % | z11 |
| 4 | Path | Mountain, summit, desert and lakeside trails, and footpaths; up to 70 % grade; scenic | z12 |
| 5 | Water | Sea lanes about 1.2 km offshore; navigable rivers; large lakes | z8–11 |

- **Shared stretches:** where tiers share ground, the stretch takes the higher tier.
- **Crossings** depend on catchment:

  | Catchment | Roads and lanes | Paths |
  |---|---|---|
  | Under 25 km² | Ford | Stepping stones |
  | 25–150 km² | Bridge (25–30 km²: ford) | Footbridge |
  | Over 150 km² | Bridge (lanes can't cross) | Ferry crossing |

- **Ports:** the 9 Catan trade ports, plus up to 12 natural harbours. A natural harbour is scored on shelter, deep water and the land behind it.
- **Natural lines:**
  - Minor roads and paths meander, with the meander tapered at the ends.
  - All lines get Chaikin smoothing.
  - King's and major roads get hairpins above a 10 % grade.
- **Naming hooks:** every section, route, crossing, stop and port has a stable `id` and an empty `name`, ready for the name bank.

---

## 7. Forests and woodlands

### Forest districts

- **Cover:** 60–75 % wooded, as several large named forests with glades and ragged edges, and at least 2 large forests per district.
- **Thinning by the desert:**

  | Distance from desert | Wood cover |
  |---|---|
  | 0–1 km | 7 % |
  | 1–2 km | 22 % |
  | 2–3 km | 38 % |
  | 3–4 km | 50 % |
  | Beyond 4 km | Normal |

- **The woodland city:** a large forest grows near it, boosted 300 m–4 km beyond its footprint.
- **Settlements** are ringed by forest 120–650 m out.

### Other districts

Each gets 1 sizeable forest (2.5 % of the district) and 3 small woods (0.15 % each). They are kept 300 m from the district edge, 600 m from towns and 2.5 km from each other. They never exceed 5 % of the district.

| District | Trees |
|---|---|
| Pasture (wool), fields (wheat) | Broadleaf only (oak, ash) |
| Mountains (ore) | Pine only, below the 1,500 m treeline |
| Hills (brick), desert | None |

### Kept clear

| Feature | Clearance |
|---|---|
| Rivers | 8, 12, 20 or 30 m, by order |
| Lakes | 30 m |
| Crossings | 50 m |
| Coast | 40 m |
| City footprints | + 250 m |
| Settlement footprints | + 80 m |

King's and major roads cut rides (6 m and 5 m half-width). Lanes and paths stay under the canopy.

### Species

- Broadleaf on gentle ground.
- Conifers on steep or high ground, and in pinewoods. About 30 % of forests lean to pine.

### Naming

Every wood is named:
- grand names for forests of 3 km² or more, with pine names for pinewoods;
- root + suffix for smaller woods and copses.

### Rendering

- A satellite-style canopy, lit as the terrain plus the tree height (about 18 m broadleaf, 24 m conifer).
- A shadow as long as the trees are tall falls to the south-east.
- At z8–11 it is a mottle, at z12–15 clumps, and at z16 single crowns.

---

## 8. Pastures (sheep country)

The pastures are modelled on the English Lake District: walled valleys, open fell, bracken and heather, barns and folds.

### Enclosure

- **Walled share:** about **38 %** of each pasture district, so every district hits it.
- **Where walls go:** an enclosure field favours:
  - low ground,
  - valley floors,
  - land near rivers,
  - land near towns.
- **Open low ground:** large-scale noise knocks holes in the low ground, so not every valley is walled. This open meadow and common land has **no walls and no sheep**.
- **Settlement ring:** each settlement footprint gets a **300 m clear ring**, with no walls, buildings or sheep. The footprint itself has no land cover tint, which leaves room for the town's own buildings.

### Fields and walls

- **Field size** varies by place:
  - about 110 m apart in the valleys (around 1 ha);
  - up to about 520 m apart in the high intakes (around 25 ha).
- **Field shapes:** field centres come from a Poisson-disc sampler. Voronoi turns them into fields, and 12 % of fields are merged with a neighbour, so blocks vary in size and shape.
- **Walls wander** up to 22 m off straight, warped by noise at a 260 m scale.
- **Wall kinds:**

  | Kind | Where |
  |---|---|
  | `fell` | Along the intake edge |
  | `field` | Between fields |
  | `lane` | On both sides of a road |
  | `fellside` | Running uphill from the fell wall, 400–1,500 m into the fell |
  | `fold` | Round sheepfolds |

- **Wall gaps:** walls are cut at rivers (6 m), lakes (10 m), the shore (15 m), forests, towns and lane corridors (7, 5 or 4 m half-width).

### Buildings

All buildings are small, unnamed grey squares.

| Building | Rule |
|---|---|
| Field barns | One per 4–6 fields, 6–10 m, at field corners |
| Shepherds' huts | About 0.5 per km² on the open fell, 5–8 m, on gentle ground away from streams |
| Sheepfolds | Beside 40 % of huts, 7–12 m across |

### Land cover (5 m)

| Class | Share (preview) | Rule |
|---|---|---|
| In-bye grass | about 38 % | Inside the walls |
| Rough grazing | about 42 % | The open fell |
| Heather | about 8 % | High, dry tops |
| Bracken | about 5 % | A band partway up the slope; autumn russet |
| Rushes | about 1 % | Along streams and on wet flats |
| Scree | rare | Steep, high ground |
| Parched grass | 0–4 % | Within 2.5 km of the desert; tufts spill up to 700 m into the sand |
| Open meadow | about 4 % | Unwalled low ground and the settlement rings |

- **Patchiness:** bracken and heather use noise at several scales, so they come out as many patches rather than one blob.
- **Desert edge:** the change to parched grass is dithered, giving a ragged blend rather than a line.

### Rendering

- **A see-through tint** over the relief. Opacity rises with zoom:

  | Zoom | Opacity |
  |---|---|
  | z8 | 0.10 |
  | z10 | 0.15 |
  | z12 | 0.30 |
  | z14 | 0.60 |
  | z16 | 0.80 |

- **Zoomed out:** colours are blurred, so patches read as a soft mottle rather than speckle.
- **Grass:** a light mottle of yellower and deeper greens from z12, and a fine grain at z15–16.
- **Textures:** heather speckle and bracken fronds from z14.
- **Sheep at z16:** tiny cream dots in loose flocks, only on in-bye, rough grazing and heather. Never on open meadow or in settlement rings.
- **Walls** are drawn from z13 in `#6b665d`, with fell walls heavier than field walls.
- **Buildings** are `#8f8c86` with a `#4a463f` outline and a small drop shadow. Walls and buildings sit under the roads.

---

## 9. Farmland (wheat country)

The fields districts are a European patchwork of grain, green crop and freshly ploughed fields, with hedgerows and dry stone walls.

### Arable land

- **Share:** about **60 %** of each fields district is arable. The 50 m pre-pass takes 20 % extra, to allow for the road buffers, settlement rings and tracks that cut into it.
- **Field states,** by area of arable, chosen per field so the colours make a patchwork:

  | State | Share |
  |---|---|
  | Ripe grain (gold) | 60 % |
  | Green crop | 10 % |
  | Freshly ploughed (brown furrows) | 30 % |

- **Never ploughed:**
  - slopes over 14 %;
  - the floodplain;
  - rock outcrops;
  - lakes, woods and the shore (40 m).
- **Kept clear:**

  | Feature | Clearance |
  |---|---|
  | King's roads | 25 m |
  | Major roads | 18 m |
  | Minor roads | 15 m |
  | Rivers, lakes | 30 m |
  | Settlements | 250 m ring |
  | Cities | 400 m ring |

### Floodplain

- **Rule:** land within a set height of its nearest river is floodplain:

  | River order | Height |
  |---|---|
  | 1 | 0.5 m |
  | 2 | 1.2 m |
  | 3 | 2.2 m |
  | 4+ | 3 m |

  Floodplain reaches at most 1.8 km from the river.
- **Cover:** wet meadow, with reed beds along the water and boggy reed patches in the wettest hollows.

### Rock outcrops

- About **3 %** of each district.
- Scattered gravelly knolls on the higher ground: noise blobs nudged up onto rises.
- Kept off river bluffs and at least 500 m from the floodplain.
- Drawn as broken gravel and stone with grass between, not as solid slabs.

### Field layout

- **Blocks:** the land is divided into blocks about 0.7–1.3 km across, each with its own grain. A block runs along its nearest road (within 1.5 km), or otherwise across the slope.
- **Fields:** each block is split into a rectangular patchwork:
  - Field sides are **at most 2:1**, so there are no long thin strips.
  - The size is re-rolled as the block is divided (log-normal spread), so sizes are very mixed. Most fields are 0.5–10 ha, with some larger.
  - Fields average smaller near villages (about 120 m sides) and larger on the open plain (about 360 m).
  - 12 % of fields stay big on purpose.
  - 15 % are merged with a neighbour into L shapes and bigger blocks.
- **Straight lines:** hedges wander only about 6 m off straight.
- **Edges:** a 3 m grass headland runs inside every boundary, and a 6 m grass track between blocks.

### Boundaries

- **Hedges and walls:** about 40 % of the boundary length is dry stone wall and 60 % hedgerow.
  - Walls go on higher ground and round the outcrops; hedges on the lower land.
  - A large-scale noise field keeps each kind in stretches about 120 m long or more, rather than alternating field by field.
- **Hedgerow trees:** every 60–160 m along hedges, 45 % chance, crowns 4–7 m.

### In the fields

- **Lone trees and scarecrows:** about one field in ten gets one, at least 15 m inside the boundary. Two-thirds are lone trees (crowns 8–13 m) and one third are scarecrows.
- **Farmsteads:**
  - About one for every 40–80 ha of arable.
  - Each is an L-shaped farmhouse and a barn round a yard (with a shed at some), in a field corner, preferably near a road.
  - At least 400 m apart.
  - Roofs are thatched.

### Across the borders

- **Bleeding edge:** the fields spill up to **700 m** over the border into neighbouring forest, pasture and hills, thinning as they go. They don't spill into the mountains or the desert.
- **Desert edge:** approaching the desert, the farmland thins out on its own side over **4.5 km**, applied after the arable target so it always bites. The last **500 m** is bare. The unploughed ground parches in a ragged, dithered blend.

### Farms in the other districts

Farm patches cover about **4 %** of a district (**never more than 5 %**), placed where it makes sense:

| District | Where | Crops (grain / green / ploughed) | Walls vs hedges |
|---|---|---|---|
| Pasture | Near settlements (within 2.5 km), outside their rings | 30 / 40 / 30 | 75 % walls |
| Forest | Near settlements, outside their rings, where there are no trees | 50 / 20 / 30 | 15 % walls |
| Hills | Near settlements, outside their rings | 50 / 20 / 30 | 60 % walls |
| Mountains | **Coastal fringe only** (within 3 km of the shore), on the flattest, lowest ground; none inland | 45 / 30 / 25 | 90 % walls |
| Desert | None | | |

Pasture walls, huts and sheep keep off these patches.

### Land cover classes (5 m)

| Class | Notes |
|---|---|
| Grain, green crop, ploughed | Each field has its own shade (band 3) and direction (band 2) |
| Margins and tracks | Grass headlands and tracks between blocks |
| Grass | Unploughed land in the fields districts |
| Wet meadow, reeds | The floodplain |
| Rock outcrop | Gravel and stone |
| Farmyard | Packed earth round the farm buildings |
| Parched grass | Towards the desert |

Outside the fields districts, only the fields themselves are drawn.

### Rendering

- **The patchwork (`farmland.pmtiles`, z8–16):** a see-through layer over the relief.
  - Opacity rises with zoom: 0.25 at z8, 0.50 at z12, 0.72 at z14 and 0.85 at z16.
  - Up to z11 the district reads as a soft mottle. From z12 the fields show.
  - From z15, texture runs along each field's own direction: furrows in the plough, drill rows in the green crop, a fine grain in the wheat. There are also reeds and stones.
  - The base colours are softened before the texture is added, so the blur doesn't wipe out the furrows.
- **Vectors (`farm.pmtiles`, z13–16):**

  | Feature | Style | From |
  |---|---|---|
  | Hedges | `#3f5a2c` | z13 |
  | Walls | `#6b665d` | z13 |
  | Tree crowns | With a drop shadow | z14 |
  | Thatched buildings | `#c9a865` | z14 |
  | Scarecrows | A small drawn icon | z15 |

---

## 10. Brick country (hills)

The three hills districts (Penton Tors, Silford Brickhills, Yarfell Tors) are the brick resource. **Geology decides the layout: sandstone on the high ground, clay in the valley floors, and brick and pottery works between them, along the roads out of each settlement.** Rules live in `pipeline/worldgen/brick.py`; `build_brick.py` places everything, `carve_brick.py` digs it into the height map and `render_brick.py` draws the land cover.

### Colour

- **A sandy wash** over the whole district (chosen over a rosier one): soft sandstone tan, far from the old strong terracotta. The hills hex in the title and the settlement markers keep the game's brick colour.
- About **5–6 % greener meadow** (low ground, by streams and villages) and **4–5 % grey gravel and scree** (steep slopes, aprons below the tors) keep it from reading as one brick-coloured slab.

### Land cover classes (5 m)

| Class | Where |
|---|---|
| Heath, rough grass | Heath on the higher ground, grass below, in a ragged dithered mix |
| Gorse | Patches with a yellow glint |
| Sandstone tor | The top 2.5 % of each district's height |
| Green meadow, gravel and scree | As above |
| Quarry, spoil heap, clay pit, flooded pit, reeds, works yard | Under the sites |

Nothing is drawn under the woods.

### Quarries (sandstone)

- About **0.05 per km², at least 20 per district**, 1–18 ha, at least 650 m apart.
- Sited on the steepest mid-to-upper hillsides and escarpments, away from the tors and at least 600 m from a settlement.
- Each has a spoil heap downslope and a cart track (`quarry_track`) to the nearest road, up to 3 km.
- At the entrance: a **quarry office, cutting shed, store and crane base**.

### Clay pits

- About **0.05 per km², at least 12 per district**, 1–6 ha, on low, flat ground near rivers or towns.
- **Working pits (about 70 %):** raw ochre, with a **pit house, engine house and drying shed** at the rim and a cart track (`pit_track`) to the road.
- **Old pits (about 30 %): part-flooded, never full.** The whole pit is dug and its stepped walls show; the milky turquoise water sits well down inside, **set back 16–30 m from the rim** (at most a fifth of the pit's width), with a 4 m reed fringe at the waterline. Two **ruined buildings** at the rim and a footpath along the old track.
- With no road within 3 km, the access runs to the nearest settlement instead.

### Footpaths

From every quarry and pit entrance, a **workers' footpath** wanders across the fields to the nearest settlement within 3 km.

### Brickworks (Potteries-style)

- **Works streets:** units are packed shoulder to shoulder along the roads out of each settlement, on both sides, 280–1,500 m from the edge of town. Every building connects to the road by its own drive.
- **Per settlement:** cities 18–26 units, villages 8–12, harbour villages 5–8.
- **Each unit:** a yard (55–80 m) with a warehouse, drying sheds, a row of 3–6 bottle kilns and a chimney. About 60 % of kilns smoke.
- **Distribution centres:** 1–3 per settlement, at the end of the street, with 2–3 big warehouses.
- **Names:** every unit is the district's first word and a number, for example **"Silford Unit 3"**. Labels from z14.

### Carving the height map

`carve_brick.py` digs the sites into `dem5.tif`, only under each site:

| Site | Shape |
|---|---|
| Quarry | Stepped benches (6 m high, 9 m wide) cut back into the hill down to a floor at the entrance level; faces at most 35 m |
| Clay pit | A stepped hollow 3–7 m deep |
| Flooded pit | 2 m deeper |
| Spoil heap | A mound 4–10 m high |

It is safe to run again: the original heights of every window are saved in `data/brick/dem5_patches.npz` and restored newest first, only where the height map still holds what was carved. Rebuilding `dem5` simply leaves nothing to restore. Run it after `dem5` and `brick`; the 5 m relief is rendered from the carved height map in `tiles`.

### Rendering

- **Land cover (`brick.pmtiles`, z8–16):** opacity 0.55 at z8 rising to 0.72 at z16. Quarry bench stripes along each quarry's direction, gorse glints and ripples on pit water. Over quarries, spoil and pits the layer is 70 % lighter so the carved hillshade shows through; pit water stays solid.
- **Vectors (`brickworks.pmtiles`, z13–16):**

  | Feature | Style | From |
  |---|---|---|
  | Quarry and pit tracks | Brown line | z13 |
  | Footpaths | Dotted `#7a6a55` | z14 |
  | Drives | Thin line | z14 |
  | Kilns, drying sheds, warehouses | Brick red and slate | z13 |
  | Quarry and pit buildings | Stone `#8c7f6c` | z14 |
  | Ruins | Faded stone | z14 |
  | Kiln smoke | A drawn wisp | z15 |
  | Unit names | Small regular type | z14 |

---

## 11. Map furniture and visual language

- **Name:** the map is **Catan** everywhere.
- **Palette:**

  | Use | Colour |
  |---|---|
  | Parchment | `#ecdcb6` |
  | Sepia ink | `#3b2a1a` |
  | Gold | `#e0ac3c` |
  | Brick red | `#a8361f` |

  Plus the six terrain tints. The sea is `#1f4e66`, and the "table" beyond the paper is `#2a1e14`.
- **The paper's edge is the edge of the world.** The sheet is cut where the edge-of-the-world bands begin (`meta.sheet`), so the island fills the screen. The zoom-out limit is about z8.
- **The key:** a full-height parchment column printed over the eastern sea, inside the sheet (`buildKey` in `web/src/furniture/catan-furniture.js`). From the top: the north arrow, centred; the scale bar centred under it; a light grey rule; the "Key" heading. Then one column of entries: settlements, lands, roads and paths, crossings, water routes, woodland, farmland, fells and pasture, and water depth.
  - Swatches match the map style; land cover swatches are each class's average colour.
  - The layout scales itself to the column's height, and the column narrows to its widest entry, so there is no empty right half. Rows stay close within a group; any spare height goes between groups. `columns: 2` gives a two-column layout instead.
  - It is paper only: zoom out to read it, like a real map.
  - The content is the `KEY_SECTIONS` list.
  - `key: false` leaves it out, and `key: { at: [left, right] }` moves it.
- **Furniture items:**
  - **Border:** a thin band of tiny hexes in a rosette pattern, a torn parchment edge, a neatline, corner rosettes and mid-side ornaments.
  - **Title:** top-left. "Catan" in Cinzel Decorative, brick red with a gold outline. Below it sit five terrain hexes and "Traveller's guide".
  - **North arrow:** at the top of the key column, centred: a parchment hexagon. Clicking it resets north.
  - **Scale bar:** centred under the north arrow: 8 hexes at a true distance, in leagues.
  - **Sea creatures:** hex mosaics. Click one for its lore.
- **Lettering as geometry:** the furniture's few big words are font outlines (Cinzel Decorative, IM Fell English; both OFL), so no glyph server is needed. Map labels use normal SDF glyphs of the same fonts.
- **Removed on purpose:**
  - the Catan number tokens;
  - the hex-board line overlay;
  - MapLibre's own scale and compass controls, since both are printed on the sheet.

---

## 12. Place names and labels

*Designed, not yet built.*

- **Source:** hand-written names live in git as text: `places.csv`, `routes.csv`, `streets.csv` and `lore/*.md`. Hand-drawn areas (seas, faction territories) live in a GeoPackage.
- **Build:** DuckDB spatial, with no database server. The steps are:
  1. load;
  2. match IDs;
  3. assign names;
  4. derive (region, faction, label anchors, curved centrelines);
  5. check;
  6. set zooms;
  7. export.

  The output is two tile sets made with tippecanoe: `labels-player.pmtiles` and `labels-dm.pmtiles`.
- **Names stay attached through regeneration:**
  - polygons are matched by overlap (IoU > 0.5);
  - rivers by Hausdorff distance and shared outlet;
  - sites by nearest neighbour within 500 m and the same tier.

  Anything unmatched is reported, never silently dropped.
- **Label anchors:** the maximum inscribed circle, not the centroid. Seas and long regions get curved centrelines.
- **Checks** (the build fails on any error):
  - names are unique within their kind;
  - places sit on land or water as their kind requires;
  - every rebel site has a front business that exists;
  - DM-only places are marked as such.
- **Styling:**
  - Regions: Cinzel Decorative in spaced caps.
  - Everything else: IM Fell English.
  - Water names: italic and sea-green.
- **Collisions:** MapLibre resolves them in the browser, ordered by a priority derived from kind, tier and size.

---

## 13. Zoom plan

| Zoom | What appears |
|---|---|
| z6 | Cities, king's roads |
| z8 | Whole-sheet view (zoom-out limit), region borders, sea lanes, forest and pasture tints begin |
| z9 | Settlements, major roads |
| z10 | Settlement names |
| z11 | Minor roads, soft land cover patches |
| z12 | Paths, footprints; open sea and 50 m coast stop |
| z13 | 5 m relief, 1 m coastline, river water shapes, fell walls |
| z13 | Hedges and field walls in the wheat country |
| z14 | Field walls, land cover textures, small islets, farmsteads |
| z15 | Most detailed relief tiles (enlarged above) |
| z14 | Brickworks unit names, quarry and pit buildings, footpaths |
| z15 | Scarecrows, furrows and drill rows, kiln smoke |
| z16 | Tree crowns, barns and huts in full, sheep |

---

## 14. Layer order

From bottom to top:

1. Sea and depth bands
2. Relief: 50 m `relief`, then 5 m `relief-detail`
3. `pasture-cover`, the fell land cover tint, `farm-cover`, the field patchwork, then `brick-cover`
4. `forest-canopy`
5. Region borders, rivers, then `water-depth` (lakes and rivers, deepest on top), `lake-shore` and `river-banks`
6. `farm-walls`, `farm-hedges`, `farm-trees`, `farm-scarecrows`, `farm-buildings`, then the pasture `walls`, `buildings-shadow`, `buildings`, then `quarry-tracks`, `pit-footpaths`, `brickworks-drives`, the site and brickworks buildings, `kiln-smoke` and `brickworks-units`
7. Waterways, then roads by tier
8. `coastline-hd`
9. Footprints, settlement and city markers
10. Labels, including `forest-labels`
11. Map furniture: the sheet, creatures and title

---

## 15. Hosting

- **Tiles:** PMTiles on Cloudflare R2, read with HTTP range requests and a CORS rule.
- **Site:** GitHub Pages or Cloudflare Pages.
- **Builds:** heavy builds (5 m height map, 1 m coastline, forests, pastures) run locally or on a server, not in GitHub Actions.
- **What gets uploaded:** large intermediates (`dem5.tif`, `forest5.tif`, `landcover5.tif`, `farm5.tif`, `brick5.tif`, `dem5_patches.npz`) stay local. Only `.pmtiles` files are uploaded.
- **DM tiles** sit behind Cloudflare Access or stay local. An unlisted public URL is not secret.

---

## 16. Status and roadmap

**Built:**
- the board and 50 m world (regions, rivers, lakes, relief);
- the 5 m height map;
- the 1 m coastline;
- settlements and cities with hex markers;
- the transport network and ports;
- forests;
- farmland;
- brick country (quarries, clay pits, brickworks, carved height map);
- pastures;
- the map furniture;
- music by region.

**Next:**
1. Run the full island builds and tune the coast, mountains, dunes and terraces at z13–16.
2. Town plans from each settlement's brief (`towns.pmtiles`): streets, buildings, the market square.
3. Contours and coast bands from the 5 m and 1 m data.
4. The labels system and name bank import.
5. Treatments for the remaining resources in the same style: mountains (ore), desert.
6. Story state: embargo roads, faction borders by era, places revealed to players.
