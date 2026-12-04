#!/usr/bin/env bash
# Build PMTiles from the per-layer files in data/.
#
# Every .geojson / .fgb file in a folder becomes a layer named after the file
# (rivers.geojson -> "rivers"), and each folder becomes one .pmtiles archive:
#   data/world/  -> web/public/tiles/world.pmtiles   (z4-14)
#   data/towns/  -> web/public/tiles/towns.pmtiles   (z13-17, once it exists)
#   data/coast/  -> web/public/tiles/coast.pmtiles   (z12-16, the 1 m coastline, if built)
#   data/forest/ -> web/public/tiles/forest.pmtiles  (z8-15, named forests, if built)
#   data/forest/forest5.tif -> web/public/tiles/canopy.pmtiles (z8-16, tree cover, if built)
#   data/pasture/ -> web/public/tiles/pasture.pmtiles (z13-16, walls and small buildings, if built)
#   data/pasture/landcover5.tif -> web/public/tiles/landcover.pmtiles (z8-16, fell land cover)
#   data/water/ -> web/public/tiles/water.pmtiles (z8-16, 1 m lakes and rivers with depth bands, if built)
#   data/farm/ -> web/public/tiles/farm.pmtiles (z13-16, hedges, walls, trees, farmsteads, if built)
#   data/farmland/farm5.tif -> web/public/tiles/farmland.pmtiles (z8-16, the field patchwork)
#   data/brickworks/ -> web/public/tiles/brickworks.pmtiles (z13-16, works, site buildings, tracks, if built)
#   data/brick/brick5.tif -> web/public/tiles/brick.pmtiles (z8-16, brick country land cover)
#   data/terrain/dem.tif -> web/public/tiles/relief.pmtiles  (shaded relief images, z5-12)
#   data/terrain/dem5.tif -> web/public/tiles/relief5.pmtiles (close-up relief, z13-15, if built)
#
# Per-feature minzoom comes from the "tippecanoe": {"minzoom": N} hint that
# the pipeline writes on each feature.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$ROOT/web/public/tiles"
mkdir -p "$OUT"

if ! command -v tippecanoe >/dev/null 2>&1; then
  echo "tippecanoe not found. Use the dev container, 'brew install tippecanoe', or see README." >&2
  exit 1
fi

build_archive () {
  local name="$1" minz="$2" maxz="$3"
  local dir="$ROOT/data/$name"
  shopt -s nullglob
  local files=("$dir"/*.geojson "$dir"/*.fgb)
  shopt -u nullglob
  if [ ${#files[@]} -eq 0 ]; then
    echo "skip $name (no layers in data/$name)"
    return
  fi
  echo "building $name.pmtiles from ${#files[@]} layers (z$minz-$maxz)"
  tippecanoe \
    --output="$OUT/$name.pmtiles" \
    --force \
    --minimum-zoom="$minz" \
    --maximum-zoom="$maxz" \
    --name="$name" \
    --attribution="Hex World Atlas (fictional world)" \
    --no-tile-size-limit \
    --no-feature-limit \
    --no-simplification-of-shared-nodes \
    --quiet \
    "${files[@]}"
}

build_archive world 4 14
build_archive towns 13 17
build_archive coast 12 16   # the 1 m coastline (`make coast`), if built
build_archive forest 8 15   # named forests, woods and copses (`make forest`), if built
build_archive pasture 13 16 # dry stone walls and small buildings (`make pasture`), if built
build_archive water 8 16    # 1 m lakes and rivers with depth bands (`make water`), if built
build_archive farm 13 16    # hedges, walls, trees, farmsteads, scarecrows (`make farmland`), if built
build_archive brickworks 13 16 # brickworks, quarry and pit buildings, tracks, footpaths (`make brick`), if built

# Height map -> shaded-relief image pyramid (TerraTexture), relief.pmtiles
if [ -f "$ROOT/data/terrain/dem.tif" ]; then
  echo "rendering relief.pmtiles from data/terrain/dem.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/render_relief.py"
fi
# Close-up relief (z13+) from the 5 m height map, if it has been built (`make dem5`)
if [ -f "$ROOT/data/terrain/dem5.tif" ]; then
  echo "rendering relief5.pmtiles from data/terrain/dem5.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/render_relief_detail.py"
fi
# Forest canopy (satellite-style tree cover), if the forests have been grown (`make forest`)
if [ -f "$ROOT/data/forest/forest5.tif" ]; then
  echo "rendering canopy.pmtiles from data/forest/forest5.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/render_forest.py"
fi
# The field patchwork, if built (`make farmland`)
if [ -f "$ROOT/data/farmland/farm5.tif" ]; then
  echo "rendering farmland.pmtiles from data/farmland/farm5.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/render_farmland.py"
fi
# Brick country land cover, if built (`make brick`)
if [ -f "$ROOT/data/brick/brick5.tif" ]; then
  echo "rendering brick.pmtiles from data/brick/brick5.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/render_brick.py"
fi
# Fell land cover for the pasture districts, if built (`make pasture`)
if [ -f "$ROOT/data/pasture/landcover5.tif" ]; then
  echo "rendering landcover.pmtiles from data/pasture/landcover5.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/render_landcover.py"
fi
# Optional: raw heights as terrain.pmtiles (for 3D terrain / height lookups later):
#   python pipeline/build_terrain_tiles.py

# The web app reads bounds/centre/zooms from here.
cp "$ROOT/data/world/meta.json" "$OUT/meta.json"

# Route graph for the journey planner (roads + waterways + height map).
"${PYTHON:-python3}" "$ROOT/pipeline/build_routing.py"
ls -lh "$OUT"
