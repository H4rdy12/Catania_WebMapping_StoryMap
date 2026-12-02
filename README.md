# Hex World Atlas

A Catan-inspired fantasy world, generated with Python, tiled as
[PMTiles](https://docs.protomaps.com/pmtiles/) and shown as a zoomable
[MapLibre GL JS](https://maplibre.org/) story map. It's meant to grow into a D&D
campaign map: zoom into settlements, click places, read the story.

**Current stage: 6. Transport network and ports.** The 19-hex Catan board is now a hidden
plan. From it the pipeline generates a height map, which gives organic regions,
a coastline with bays, coves and islets, shaded relief, contours and sea depths.
Ports sit on the real coast, "the edge of the world" frames the west and east,
and clicking a region shows its name, terrain, resource and number.

## Quick start

### Option A: GitHub Codespaces or a VS Code dev container (recommended)

Everything is preinstalled, including tippecanoe.

1. Open the repo in a Codespace, or run **Dev Containers: Reopen in Container** in VS Code (needs Docker).
2. Run:
   ```bash
   make tiles   # generate the world and build PMTiles
   make dev     # open http://localhost:5173
   ```

### Option B: on your own machine

You need Python 3.11+ (TerraTexture requires it), Node 20+ and [tippecanoe](https://github.com/felt/tippecanoe):

- **macOS:** `brew install tippecanoe`
- **Linux:** build from source (see `.devcontainer/Dockerfile`)
- **Windows:** use WSL or Option A

Then run:

```bash
python3 -m venv .venv && source .venv/bin/activate
make setup
make tiles
make dev
```

Run `make help` to list all the tasks.

## How it fits together

```
config/world.yml ──► pipeline/build_world.py ──► data/terrain/dem.tif   (height map)
                                             └─► data/world/*.geojson  (one file per layer)
config/palette.json                                     │
        │                         scripts/build_tiles.sh (tippecanoe + render_relief.py)
        │                                               ▼
        └──────────► web/src/style.js ◄──── web/public/tiles/world.pmtiles + relief.pmtiles
                            │
                     MapLibre map (Vite) ──► dist/ ──► GitHub Pages
```

| Path | What it is |
|---|---|
| `config/world.yml` | Seed, hex size, board layout, terrain bag, number tokens, ports, per-layer minzooms |
| `config/palette.json` | Every colour on the map; the style is built from this |
| `pipeline/` | Python world generator (`worldgen/` package) and tests |
| `data/<archive>/` | Generated layers, one GeoJSON/FlatGeobuf file per layer (see `data/README.md`) |
| `scripts/build_tiles.sh` | Turns each `data/<archive>/` folder into one `<archive>.pmtiles` |
| `web/` | MapLibre app: `style.js` (layers), `main.js` (map, hover, popups) |
| `story/` | Narrative content, joined to features by `story_id` (coming soon) |

### Layers in `world.pmtiles`

`hexes`, `regions`, `land`, `coast_bands`, `rivers`, `lakes`, `bathymetry`, `contours`,
`world_edge`, `ports`, `tokens`, `labels`

`relief.pmtiles` is a pre-rendered image pyramid, built satellite-style: for each zoom level,
the height map is averaged down to that zoom's pixel size and rendered with
[TerraTexture](https://github.com/H4rdy12/TerraTexture). Each level combines:

- the palette colours from `relief.stops` in `palette.json`,
- the biome tints,
- a hillshade soft-light-blended with profile and planform curvature.

Curvature is calculated per level, so zoomed out you see ranges and valley systems, and
zoomed in you see individual gullies. The contrast stretches are set once per level across
the whole island, and tiles are rendered in blocks with overlapping margins, so there are
no seams. The rendering settings are under `render` in `palette.json`.

`python pipeline/build_terrain_tiles.py` can also export the raw heights as `terrain.pmtiles`,
for 3D terrain later.

## How the terrain is made

All the code is in `pipeline/worldgen/terrain.py`, and the settings are under `terrain:` in `config/world.yml`.

1. **Organic regions.** Each hex centre is jittered (`jitter`). Every pixel is pushed
   around by smooth noise (`warp_m`, `warp_scale_m`) before being assigned to the
   nearest centre. The result is the hex layout with wiggly borders.
2. **Coastline.** The shore starts at the land/sea hex border. Large, smooth noise then
   pushes stretches of coast in and out (`bays_m`, `bay_scale_m`), and finer noise adds
   coves and islets (`coast_noise_m`, `coast_scale_m`).
3. **Heights.** Each terrain has a base height, extra relief and a "ridged" share, set
   in `biomes:`. These are blended across borders (`blend_m`). Layered noise adds
   rolling land, and ridged noise adds mountain crests and valleys. Land rises over
   `coastal_plain_m` from the shore, and the sea deepens over `shelf_m`.

4. **Rivers, lakes and erosion** (`worldgen/hydrology.py`, settings under `hydrology:`). This runs on a
   200 m copy of the height map:
   - **Filling:** a priority flood from the coast fills pits so every cell drains to the sea.
   - **Flow:** D8 steepest descent gives each cell's flow direction, and flow accumulation
     gives the area draining through it.
   - **Erosion:** every channel cuts a V-shaped valley. Valleys get deeper and wider with
     a bigger catchment and on higher ground. This is what gives the mountains their
     ridges and valleys.
   - **Lakes:** they form in deep hollows, capped at `lake_max_depth_m`.
   - **Deserts are completely dry.** No rain falls there, and water can't flow through:
     rivers reaching a desert soak into the sand at its edge. Inside, there are no streams,
     lakes, valleys or river boats, and towns are oasis towns that rely on deep wells.
   - **River lines:** these carry their Strahler order, so big rivers appear first and
     streams appear as you zoom in.

Generation takes about 45 seconds at 50 m resolution. To try settings quickly, set
`resolution_m: 150`, which runs in a few seconds. Open `data/terrain/dem.tif` in QGIS to inspect it.

## Cities and settlements

The code is in `pipeline/worldgen/settlements.py`. Every rule and building list is in `config/settlements.yml`.

- **Suitability.** Sites are scored on a 100 m grid. The factors are multiplied together:
  - flat ground across the whole footprint,
  - fresh water nearby (river or lake; the coast counts for less; a well is the fallback),
  - not on the river bank,
  - not too high,
  - farmland within reach.
  Cities also want a sheltered harbour or a big river.
- **Factions** are the six terrain folk. Each has at least one city, at its best city site.
  Not every region has a city. The best city is the capital, the next two are walled cities
  and the rest are free towns.
- **Settlements.** Every region gets at least 3, and up to 5 where the land is good. Every
  Catan port gets a harbour village beside it.
- **Building programmes.** These are the brief for the town plans. Every settlement has:
  - 30+ homes,
  - a tavern, church, stables, smithy and doctor,
  - a square with a well,
  - a market with 5+ stalls.

  Every city has:
  - 200+ homes, some empty or ruined,
  - walls and gates by status: the capital has a stone curtain wall and 4 gates; a free
    town has a timber palisade and 2 gates,
  - a palace, castle or estate,
  - a library, university, grand market and barracks,
  - taverns, betting shops and distilleries,
  - guilds for the trades of the surrounding land.
- **Ground levelling.** The height map is smoothed under each footprint, so towns sit on
  plausible ground and the relief, contours and town plans agree.

Click a city or settlement on the map to see its brief.

## Transport network

There are five tiers: king's roads, major roads, minor roads (lanes), paths (mountain, summit,
desert and lakeside trails) and water (coastal sea lanes, river boats, lake ferries and ferry
crossings), plus ports at natural coves. All of it is built by least-cost network analysis over
the terrain, and every section, crossing and stop has a field ready for a name.

**[docs/transport-network/README.md](docs/transport-network/README.md)** has the hierarchy
diagrams, symbology table, the maths behind each step, and a tuning guide.

## How zoom works (what appears when)

Three things work together:

1. **Data:** the pipeline writes a `minzoom` (and `rank`) onto every feature.
2. **Tiles:** tippecanoe reads the `"tippecanoe": {"minzoom": N}` hint and leaves the
   feature out of tiles below zoom N. It also simplifies shapes at low zooms.
3. **Style:** each MapLibre layer has its own `minzoom`/`maxzoom`, zoom-based sizes and
   fades, and `symbol-sort-key` so that the most important label wins when labels collide.

For this world's size: the whole board fits a laptop screen at about **z8**, the island
fills it at about **z9–10**, and town detail will live at **z15+**. The zoom badge in the
bottom-right shows the current zoom. Add `?debug` to the URL to see tile boundaries.

## Music

Click **♪ Play music** (top-right). Browsers only allow sound after a click. The
track then follows the view, crossfading as it changes:

- **Zoomed out** (below `zoom.overview_below` in `config/music.json`): the overview theme.
- **Zoomed in:** the hex at the centre of the screen picks the track by terrain
  (forest, desert…) or zone (sea, edge of the world).
- **Data override:** any feature under the centre with a `music` property wins, so
  towns, dungeons or special regions can set their own theme from the data.

Tracks live in `web/public/music/`. The ones included are synthesised placeholders
(`scripts/make_placeholder_music.py`). Replace them with real tracks using the same
file names, or edit `config/music.json`. Keep each file small (64–128 kbps MP3,
1–3 minutes, made to loop), and check each track's licence before publishing.
Creative Commons BY tracks need a credit, for example in the map's attribution.

## Deploying to GitHub Pages

1. Push to GitHub.
2. Go to **Settings → Pages → Build and deployment → Source** and choose **GitHub Actions**.
3. Every push to `main` runs `.github/workflows/build-and-deploy.yml`: lint, test,
   generate, tile and build, then deploy. Pull requests build but don't deploy.

Generated data and tiles are never committed; CI rebuilds them from the code and the seed.

## Roadmap

1. ~~Hex island, sea and world edge, with zooming~~ ✅
2. ~~Organic regions, height map, coastline, relief, hillshade, contours~~ ✅
3. ~~Rivers, lakes, valley erosion, TerraTexture relief pyramid~~ ✅
4. ~~Sites for cities and settlements, with building programmes~~ ✅
5. 5 m master height map, built in blocks: landform detail (coves/cliffs/beaches, dunes, terraces, rolling pasture), relief pyramid to z15
6. ~~Transport network: king's, major and minor roads, paths, river boats, lake ferries, ports and sea lanes~~ ✅
7. Town plans built from each settlement's programme (streets, buildings) in `towns.pmtiles`
8. Detailed coastline at zoom 16+, and the first town plan in `towns.pmtiles` with clickable story popups
9. Woodland, fields, quarries, glaciers and volcanoes; story chapters; a DM/player toggle; self-hosted fonts; tiles hosted on R2

## Notes

- Label fonts currently load from Protomaps' free glyph server. Self-hosting a
  handwritten font in `web/public/fonts/` is on the roadmap.
- The world sits near 0°, 0° so that Web Mercator distortion is negligible. Distances on
  the scale bar are "real" kilometres in the fictional world.
- Change `seed` in `config/world.yml` to reshuffle the terrain, numbers, ports and names.
