#!/usr/bin/env bash
# Build PMTiles from the per-layer files in data/.
#
# Every .geojson / .fgb file in a folder becomes a layer named after the file
# (rivers.geojson -> "rivers"), and each folder becomes one .pmtiles archive:
#   data/world/  -> web/public/tiles/world.pmtiles   (z4-14)
#   data/towns/  -> web/public/tiles/towns.pmtiles   (z13-17, once it exists)
#   data/terrain/dem.tif -> web/public/tiles/terrain.pmtiles (raster DEM, z5-12)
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

# Raster height map -> terrain.pmtiles (Python, no extra CLI tools needed)
if [ -f "$ROOT/data/terrain/dem.tif" ]; then
  echo "building terrain.pmtiles from data/terrain/dem.tif"
  "${PYTHON:-python3}" "$ROOT/pipeline/build_terrain_tiles.py"
fi

# The web app reads bounds/centre/zooms from here.
cp "$ROOT/data/world/meta.json" "$OUT/meta.json"
ls -lh "$OUT"
