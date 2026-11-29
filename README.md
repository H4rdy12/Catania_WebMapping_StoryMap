# Catania WebMapping | Story Map | Fun Project

A Catan-inspired fantasy world, generated with Python, tiled as
[PMTiles](https://docs.protomaps.com/pmtiles/) and shown as a zoomable
[MapLibre GL JS](https://maplibre.org/) story map. It's meant to grow into a D&D
campaign map: zoom into settlements, click places, read the story.

**Current stage: 1. Basic hex board.** It has a 19-hex island, a coastal sea ring
with 9 ports, open sea, and "the edge of the world" on the west and east.
Clicking a hex shows its name, terrain, resource and number.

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

You need Python 3.11+, Node 20+ and [tippecanoe](https://github.com/felt/tippecanoe):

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
config/world.yml ──► pipeline/build_world.py ──► data/world/*.geojson  (one file per layer)
config/palette.json                                     │
        │                                   scripts/build_tiles.sh (tippecanoe)
        │                                               ▼
        └──────────► web/src/style.js ◄──── web/public/tiles/world.pmtiles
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

`hexes`, `land`, `coast_bands`, `world_edge`, `ports`, `tokens`, `labels`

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
2. Softened, organic region borders (jittered Voronoi with noise-warped edges) and a height map (DEM) shown as hillshade (`terrain.pmtiles`)
3. Coastline (coves, headlands, beaches) and rivers derived from the DEM
4. Woodland, glaciers, volcanoes and dunes, each with ranks and textures
5. Settlements (suitability analysis), least-cost roads, and basic and specialist ports
6. First detailed town in `towns.pmtiles`, with clickable story popups
7. Story chapters, a DM/player toggle, self-hosted handwritten fonts and visual polish

## Notes

- Label fonts currently load from Protomaps' free glyph server. Self-hosting a
  handwritten font in `web/public/fonts/` is on the roadmap.
- The world sits near 0°, 0° so that Web Mercator distortion is negligible. Distances on
  the scale bar are "real" kilometres in the fictional world.
- Change `seed` in `config/world.yml` to reshuffle the terrain, numbers, ports and names.
