# Catan: wheat country (farmland)

This update covers both the wheat districts and the other districts that now farm a little.

**In the wheat (fields) districts:**
- A European patchwork of fields covering about 60 % of each district: ripe grain, green crop and freshly ploughed earth.
- Hedgerows and dry stone walls around the fields.
- Thatched farmsteads.
- Lone trees and scarecrows.
- Rock outcrops.
- Wet meadows on the floodplains.

**Elsewhere:**
- Small farm patches in the other districts: about 4 %, never more than 5 %. In the forests, pastures and hills they sit near the settlements; in the mountains, only on the coast; in the desert, none.
- A bleeding edge where the fields spill over into neighbouring districts.
- A thinning-out towards the desert.

Apply this **after** the pasture update (`catan-pasture-1dec.zip`), because it changes some of the same files.

## What's in the zip

| File | New or changed | What it does |
|---|---|---|
| `pipeline/worldgen/farmland.py` | new | The rules: settings, land cover classes, field splitting, field states |
| `pipeline/build_farmland.py` | new | Builds `data/farmland/` (`fields.geojson`, `farm5.tif`) and `data/farm/` (hedges and walls, trees, farmsteads, scarecrows) |
| `pipeline/render_farmland.py` | new | Turns `farm5.tif` into `farmland.pmtiles` (z8–16) |
| `pipeline/tests/test_farmland.py` | new | 5 tests: field shapes and sizes, state shares, land cover classes, seamless blocks |
| `pipeline/render_landcover.py` | changed | Can now render other land cover layers too; farmland reuses it |
| `pipeline/worldgen/pasture.py` | changed | No sheep on farm patches |
| `pipeline/build_pasture.py` | changed | Pasture walls and huts keep off farm patches; new `--farmland` option |
| `web/src/style.js` | changed | Adds the `farm-cover`, `farm-walls`, `farm-hedges`, `farm-trees`, `farm-scarecrows` and `farm-buildings` layers |
| `web/src/main.js` | changed | Loads `farmland` and `farm` if their archives exist |
| `web/src/markers.js` | changed | Draws the scarecrow icon |
| `scripts/build_tiles.sh` | changed | Builds `farm.pmtiles` (z13–16) and renders `farmland.pmtiles` |
| `Makefile` | changed | New `make farmland` target |
| `docs/DESIGN.md` | changed | New section 9, "Farmland (wheat country)", with every rule; later sections renumbered |

## Steps

Run all commands from the repo root, `Catania_WebMap/`.

### 1. Copy the files in

```bash
unzip -o ~/Downloads/catan-farmland-3dec.zip -d .
git status          # 4 new files, 9 modified
```

There are no config edits this time. Every setting has a default in `pipeline/worldgen/farmland.py`.

### 2. Run the tests

```bash
python -m pytest -q
```

You should see `39 passed`.

### 3. Rebuild in the new order: forest, then farmland, then pasture

Order matters:
- Fields keep out of the woods, so forest comes first.
- Pasture walls and sheep keep off the farm patches, so pasture comes last and must be rebuilt.

```bash
make forest      # skip if data/forest/ is already up to date
make farmland
make pasture     # rebuild, so the walls avoid the new farm patches
```

During `make farmland`, the log prints:
- a line for each wheat district (arable %, floodplain %, outcrop %);
- a "farmed" line for each other district, at about 4.0 %. Only mountain districts with a coastline get one;
- a summary line like:
  ```
  wrote N fields (grain 60%, green 10%, ploughed 30%), ... trees, ... scarecrows, ... farmsteads
  ```
- and the land cover shares.

Expect roughly a minute for the 50 m pre-pass and the vectors, plus about 6–10 s per 5 m block per core.

For a quick look at one area, use the same `--bbox` option as before, for example around Brackford:

```bash
python pipeline/build_farmland.py --bbox 0.08 -0.53 0.37 -0.21
```

### 4. Build the tiles

```bash
./scripts/build_tiles.sh
```

Look for `building farm.pmtiles from 4 layers (z13-16)` and `rendering farmland.pmtiles ...`, with z8–16 lines that end in `wrote farmland.pmtiles`.

### 5. Look at it

```bash
cd web && npm run dev
```

Do a hard reload (Ctrl/Cmd + Shift + R) and zoom in on a wheat district, for example Calby Vale around Brackford. You should see:

- **z10–11:** a gold, green and brown mottle. Green floodplain meadows run along the rivers.
- **z12:** individual fields, a clear ring round each settlement, and grey-buff outcrop knolls. Near the desert (the east side of Thornstead Vale), the fields thin out into parched grass.
- **z13–14:**
  - hedges (dark green) and stone walls (grey);
  - small farm patches near the villages in the neighbouring forest, pasture and hills;
  - fields spilling over the borders;
  - farms on Morley Peaks' coast around Hoffell and Holdale, but none inland in the mountains.
- **z15–16:**
  - furrows and drill rows, each running along its own field;
  - hedgerow trees;
  - thatched farmsteads;
  - the odd lone tree or scarecrow.

### 6. Commit and push

```bash
git add pipeline/worldgen/farmland.py pipeline/build_farmland.py pipeline/render_farmland.py \
        pipeline/tests/test_farmland.py pipeline/render_landcover.py pipeline/worldgen/pasture.py \
        pipeline/build_pasture.py web/src/style.js web/src/main.js web/src/markers.js \
        scripts/build_tiles.sh Makefile docs/DESIGN.md
git commit -m "Farmland: wheat patchwork, hedges and walls, farmsteads, farm patches in other districts"
git push
```

Upload `farmland.pmtiles` and `farm.pmtiles` to R2 with the rest. Also re-upload `pasture.pmtiles` and `landcover.pmtiles`, since pasture was rebuilt. `farm5.tif` stays local.

## Tuning

All settings are in `DEFAULTS` at the top of `pipeline/worldgen/farmland.py`. You can also override any of them under a `farmland:` section in `config/world.yml`.

| Setting | Default | What it changes |
|---|---|---|
| `arable_share` | `0.60` | Share of each wheat district that is fields |
| `states` | grain `0.60`, green `0.10`, ploughed `0.30` | Field mix in the wheat districts |
| `fields.size_m` | `[120, 360]` | Typical field side, near villages and out on the plain |
| `fields.size_spread` | `0.55` | How much field sizes vary |
| `fields.max_aspect` | `2.0` | Longest side ÷ shortest side |
| `boundaries.wall_share` | `0.4` | Share of boundary length that is wall in the wheat districts |
| `lone.share` | `0.1` | Share of fields with a lone tree or scarecrow |
| `bleed.m` | `700` | How far fields spill into neighbouring districts |
| `desert_edge.fade_m`, `desert_edge.clear_m` | `4500`, `500` | How far before the desert the fields thin out, and the bare strip at the border |
| `other.share` | `0.04` | Farm patches in the other districts (capped by `other.max_share`, `0.05`) |
| `other.terrains.*` | | Where each district farms, its crop mix and wall share |
| `floodplain.height_m` | | How high above each river order the floodplain reaches |

Colours, opacity by zoom and textures are at the top of `pipeline/render_farmland.py`. Those only need the renderer re-run, not `make farmland`.
