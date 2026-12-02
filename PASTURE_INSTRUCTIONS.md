# Catan: sheep country for the pasture districts

This update adds dry stone walls, field barns, shepherds' huts and sheepfolds, and fell land cover to the pasture districts.

The land cover is in-bye grass, rough grazing, autumn bracken, heather, rushes, parched grass by the desert and open meadow. Sheep appear at z16. The rolling swell is also raised from 3 m to 6 m.

## What's in the zip

| File | New or changed | What it does |
|---|---|---|
| `pipeline/worldgen/pasture.py` | new | The rules: settings, land cover classes, noise, field seeds and wall warping |
| `pipeline/build_pasture.py` | new | Builds `data/pasture/`: `walls.geojson`, `buildings.geojson` and `landcover5.tif` |
| `pipeline/render_landcover.py` | new | Turns `landcover5.tif` into `landcover.pmtiles` (z8–16) |
| `pipeline/tests/test_pasture.py` | new | 3 tests: classes and the settlement ring, seamless blocks, and field spacing |
| `pipeline/worldgen/detail.py` | changed | Pasture `swell_m` goes from 3 to 6 |
| `web/src/style.js` | changed | Adds the `pasture-cover`, `walls`, `buildings-shadow` and `buildings` layers |
| `web/src/main.js` | changed | Loads `landcover` and `pasture` if their archives exist |
| `scripts/build_tiles.sh` | changed | Builds `pasture.pmtiles` (z13–16) and renders `landcover.pmtiles` |
| `Makefile` | changed | New `make pasture` target |

## Steps

Run all commands from the repo root, `Catania_WebMap/`.

### 1. Copy the files in

Unzip over the repo. The zip keeps the repo's folder layout, so every file lands in the right place:

```bash
unzip -o ~/Downloads/catan-pasture-1dec.zip -d .
git status          # should list the 9 files above (4 new, 5 modified)
```

### 2. Make one edit to `config/world.yml`

This step makes the pasture hills roll more. Find the line in the `detail:` section, around line 150:

```yaml
  pasture:   { swell_m: 3, swell_scale_m: 650 }
```

Change the `3` to `6`:

```yaml
  pasture:   { swell_m: 6, swell_scale_m: 650 }
```

### 3. Run the tests

```bash
python -m pytest -q
```

You should see `35 passed`.

### 4. Rebuild the 5 m height map

The bigger swell lives in the 5 m height map, so the height map has to be rebuilt:

```bash
make dem5
```

This takes as long as it did before. If you skip it, everything else still works, but the hills stay at the old 3 m swell.

### 5. Build sheep country

Build the forests first (`make forest`), because walls are kept out of woods:

```bash
make pasture
```

This writes the following files to `data/pasture/`:
- `walls.geojson`, with walls of kind `fell`, `field`, `lane`, `fellside` and `fold`;
- `buildings.geojson`, with buildings of kind `barn` and `hut`;
- `landcover5.tif`.

The log prints every district at about 38 % walled, plus the land cover shares. Expect roughly:
- in-bye 38 %;
- rough grazing 40 %;
- heather 8 %;
- bracken 5 %;
- open meadow 4 %;
- parched grass 0–4 %, depending on how close the desert is.

For a quick look at one area only, add `--bbox W S E N` in map coordinates. For example:

```bash
python pipeline/build_pasture.py --bbox 0.05 0.23 0.39 0.53
```

### 6. Build the tiles

```bash
./scripts/build_tiles.sh
```

Look for two lines in the output:
- `pasture: ... z13-16` for the walls and buildings;
- `rendering landcover.pmtiles ...` followed by z8 to z16 lines, ending in `wrote landcover.pmtiles`.

### 7. Look at it

```bash
cd web && npm run dev
```

Do a hard reload in the browser (Ctrl/Cmd + Shift + R). Then zoom into a pasture district such as Galton Meadows. You should see:
- **z10:** barely any change, with the valleys slightly greener and the tops slightly duskier.
- **z12:** a soft mottle of russet bracken and dusky heather, and parched grass near the desert.
- **z13–14:** fell walls appear first, then field walls.
- **z16:** grass grain, barns at field corners, huts and folds on the open fell, and sheep.

Around every settlement there is a 300 m ring with no walls and no sheep.

### 8. Commit and push

```bash
git add pipeline/worldgen/pasture.py pipeline/build_pasture.py pipeline/render_landcover.py \
        pipeline/tests/test_pasture.py pipeline/worldgen/detail.py \
        web/src/style.js web/src/main.js scripts/build_tiles.sh Makefile config/world.yml
git commit -m "Pasture: dry stone walls, barns, huts and fell land cover"
git push
```

`data/` and `*.pmtiles` are gitignored as usual, so upload `pasture.pmtiles` and `landcover.pmtiles` to R2 along with the other archives.

## Tuning

All the settings are in `DEFAULTS` at the top of `pipeline/worldgen/pasture.py`:

| Setting | Default | What it changes |
|---|---|---|
| `enclosed_share` | `0.38` | Share of each district that is walled |
| `bracken_share`, `heather_share` | `0.06`, `0.08` | Amounts of bracken and heather |
| `field.small_m`, `field.large_m` | `110`, `520` | Field sizes, from the valley floor up to the high intakes |
| `barns.fields_per_barn` | `[4, 6]` | How many fields share one barn |
| `open_lowland.level` | `0.12` | Raise it for fewer open meadows, lower it for more |
| `town_buffer_m` | `300` | Width of the clear ring around each settlement |
| `desert_edge.fade_m`, `desert_edge.bleed_m` | `2500`, `700` | How far the parching reaches into the pasture, and how far it spills into the sand |

Colours, opacity by zoom and sheep density are at the top of `pipeline/render_landcover.py`. Those only need `render_landcover.py` re-run, not `make pasture`.
