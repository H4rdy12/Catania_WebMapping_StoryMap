# Catan: lakes and rivers at 1 m, with depth shading

This update has three parts.

**Lakes**
- Lake shores are traced at 1 m, the same way as the coastline:
  - rocky coves and points where the land behind is rocky;
  - smooth bays elsewhere;
  - held still at river mouths, landings and lakeside towns.
- They are filled with a depth gradient like the sea's, but lighter and more gradual: a pale shallow shelf at the shore that deepens slowly towards the middle. Bigger lakes are deeper.

**Rivers**
- At close zoom, rivers become water shapes, not just lines.
- Their width grows with river size and swells and narrows along the course. Small rivers narrow to a trickle at the source.
- They have the same depth shading across them: shallow at the banks, deeper mid-stream.

**River mouths**
- Where a river meets a lake, the river's water runs on into it and blends into the lake's depth shading.
- The deep mid-channel carries furthest, so the river tapers and fades into the lake rather than stopping dead at the shore.

It also includes a small fix to the farmland build: field edges next to floodplains and settlement rings are now smooth curves instead of 50 m stair steps.

Apply this **after** the farmland update (`catan-farmland-3dec.zip`).

## What's in the zip

| File | New or changed | What it does |
|---|---|---|
| `pipeline/worldgen/lakes.py` | new | The rules: lake shore field, lake depth, river shapes, river depth |
| `pipeline/build_water_hd.py` | new | Builds `data/water/` (`lakes.geojson`, `rivers.geojson`, `water_depth.geojson`) |
| `pipeline/tests/test_water.py` | new | 4 tests: the lake shore follows the lake and stays still where held; blocks join without seams; depth bands nest and deepen; rivers vary in width |
| `pipeline/build_farmland.py` | changed | Smooth field edges against floodplains, rings and outcrops |
| `web/src/style.js` | changed | Adds the `water-depth` (shaded fills), `lake-shore` and `river-banks` layers; hides the old 50 m lakes and fades the river lines out between z13.5 and z15.5 |
| `web/src/main.js` | changed | Loads `water` if its archive exists |
| `scripts/build_tiles.sh` | changed | Builds `water.pmtiles` (z8–16) |
| `Makefile` | changed | New `make water` target |
| `docs/DESIGN.md` | changed | New subsection "Lakes and rivers at 1 m" in section 4, plus the zoom plan and layer order |

## Steps

Run all commands from the repo root, `Catania_WebMap/`.

### 1. Copy the files in

```bash
unzip -o ~/Downloads/catan-water-3dec.zip -d .
git status          # 3 new files, 6 modified
```

### 2. Run the tests

```bash
python -m pytest -q
```

You should see `43 passed`.

### 3. Build the water

Build the water after the coastline (`make coast`), because rivers are trimmed where they reach the sea:

```bash
make water
```

The log shows the lake-shore blocks counting up, then a summary like:

```
wrote 35 lakes (~240 km of shore), ~560 rivers and N depth bands
```

Expect a few minutes on a laptop. Each 512 m shore block takes about 0.8 s per core, and the rivers take well under a minute.

For a quick look at one area (Thornstead's lake):

```bash
python pipeline/build_water_hd.py --bbox -0.05 0.17 0.07 0.27
```

### 4. Optional: rebuild the farmland for the smoother field edges

```bash
make farmland && make pasture
```

### 5. Build the tiles

```bash
./scripts/build_tiles.sh
```

Look for `building water.pmtiles from 3 layers (z8-16)`.

### 6. Look at it

```bash
cd web && npm run dev
```

Do a hard reload (Ctrl/Cmd + Shift + R) and zoom in on a lake, for example Thornstead Vale's. You should see:

- **z8–12:** the lakes shaded from a pale rim to mid-blue in the middle, lighter than the sea.
- **z13–14:** river water shapes appear under the river lines. Lake shores get finer.
- **z15–16:**
  - the river lines have faded, leaving the river shapes with bank lines and a darker mid-stream;
  - the lake shore shows small coves and points (more on rocky ground);
  - at each river mouth, the river's darker channel runs a little way into the lake and fades out.

### 7. Commit and push

```bash
git add pipeline/worldgen/lakes.py pipeline/build_water_hd.py pipeline/tests/test_water.py \
        pipeline/build_farmland.py web/src/style.js web/src/main.js scripts/build_tiles.sh Makefile docs/DESIGN.md
git commit -m "Water: 1 m lakes and rivers with depth shading; rivers blend into lakes"
git push
```

Upload `water.pmtiles` to R2 with the rest. If you rebuilt them in step 4, upload `farmland.pmtiles`, `farm.pmtiles`, `pasture.pmtiles` and `landcover.pmtiles` too.

## Tuning

All settings are in `DEFAULTS` at the top of `pipeline/worldgen/lakes.py`. You can override them under a `lakes:` section in `config/world.yml`.

| Setting | Default | What it changes |
|---|---|---|
| `rock_m`, `rough_m`, `sand_m` | `45`, `6`, `14` | How far the lake shore wanders: coves and points, rough edge, bays |
| `calm_m` | `150` | How far from river mouths, landings and towns the shore is held still |
| `depth.per_sqrt_km2`, `depth.max_m` | `4.0`, `30` | How deep lakes get |
| `depth.shelf_m` | `450` | How gradually lakes deepen. Bigger means a gentler gradient |
| `bands_m` | `0 … 1050` | Where the lake depth bands sit |
| `rivers.half_width_m` | `[3, 6, 10, 15]` | River half-width by order |
| `rivers.swell` | `0.3` | How much the width varies along the river |
| `rivers.depth_m` | `[1.2, 1.8, 2.6, 3.5]` | Mid-stream depth by order |
| `rivers.mouth_m` | lake `90`, sea `50` | How far river water runs on into a lake or the sea |

The colours are in `web/src/style.js`, layer `water-depth`, as a depth-to-colour ramp. Changing them needs no rebuild, only a reload.
