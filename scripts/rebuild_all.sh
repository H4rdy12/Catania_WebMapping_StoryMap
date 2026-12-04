#!/usr/bin/env bash
# Rebuild everything, in the order the layers depend on each other, then pack the tiles.
#
#   world -> dem5 -> coast -> water -> forest -> farmland -> brick -> carve -> pasture -> tiles
#
#   water    needs coast     (rivers are trimmed at the sea)
#   farmland needs forest    (fields keep out of the woods)
#   brick    needs farmland  (quarries, pits and works keep off the fields)
#   carve    needs dem5, brick (digs the quarries and pits into the 5 m height map;
#                             safe to re-run, and the relief is rendered after it in tiles)
#   pasture  needs farmland  (walls and sheep keep off the farm patches)
#
# Usage:
#   scripts/rebuild_all.sh                    # everything
#   scripts/rebuild_all.sh --from forest      # start at a step (after a change to forests, say)
#   scripts/rebuild_all.sh --only water       # just one step (tiles are still packed at the end)
#   scripts/rebuild_all.sh --skip dem5        # leave out a step (repeatable)
#   scripts/rebuild_all.sh --workers 6        # cap the cores used by every step
#   scripts/rebuild_all.sh --no-tests         # don't run the tests first
#   scripts/rebuild_all.sh --dry-run          # print what would run
#
# Each step's output goes to the screen and to logs/rebuild-<date>/<step>.log. The script
# stops at the first step that fails and tells you which log to look at.
# Works with the bash 3.2 that ships with macOS.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"

STEPS="world dem5 coast water forest farmland brick carve pasture tiles"

cmd_for() {
  case "$1" in
    world) echo "$PY pipeline/build_world.py" ;;
    dem5) echo "$PY pipeline/build_dem5.py" ;;
    coast) echo "$PY pipeline/build_coast_hd.py" ;;
    water) echo "$PY pipeline/build_water_hd.py" ;;
    forest) echo "$PY pipeline/build_forest.py" ;;
    farmland) echo "$PY pipeline/build_farmland.py" ;;
    brick) echo "$PY pipeline/build_brick.py" ;;
    carve) echo "$PY pipeline/carve_brick.py" ;;
    pasture) echo "$PY pipeline/build_pasture.py" ;;
    tiles) echo "bash scripts/build_tiles.sh" ;;
  esac
}
what_for() {
  case "$1" in
    world) echo "50 m world: height map, regions, rivers, lakes, towns, roads, ports" ;;
    dem5) echo "5 m height map (the longest step)" ;;
    coast) echo "1 m coastline" ;;
    water) echo "1 m lakes and rivers with depth bands" ;;
    forest) echo "forests, woods and copses" ;;
    farmland) echo "fields, hedges, walls, farmsteads" ;;
    brick) echo "brick country: quarries, clay pits, brickworks, land cover" ;;
    carve) echo "quarries and pits dug into the 5 m height map" ;;
    pasture) echo "walls, barns, huts, fell land cover" ;;
    tiles) echo "every PMTiles archive into web/public/tiles/" ;;
  esac
}
is_step() { case " $STEPS " in *" $1 "*) return 0 ;; esac; return 1; }
# Steps whose script takes --workers.
WORKER_STEPS=" dem5 coast water forest farmland brick pasture "

from="" only="" workers="" tests=1 dry=0 skip=" "
while [ $# -gt 0 ]; do
  case "$1" in
    --from) from="$2"; shift 2 ;;
    --only) only="$2"; shift 2 ;;
    --skip) skip="$skip$2 "; shift 2 ;;
    --workers) workers="$2"; shift 2 ;;
    --no-tests) tests=0; shift ;;
    --dry-run) dry=1; shift ;;
    -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
done
for s in $from $only $skip; do
  is_step "$s" || { echo "unknown step: $s (steps: $STEPS)" >&2; exit 2; }
done

# Which steps to run.
run=""
started=0
[ -z "$from" ] && started=1
for s in $STEPS; do
  [ "$s" = "$from" ] && started=1
  [ $started -eq 1 ] || continue
  [ -n "$only" ] && [ "$s" != "$only" ] && [ "$s" != tiles ] && continue
  case "$skip" in *" $s "*) continue ;; esac
  run="$run $s"
done

if [ $dry -eq 0 ]; then
  command -v tippecanoe >/dev/null 2>&1 || {
    echo "tippecanoe not found: install it first (brew install tippecanoe), or use the dev container." >&2; exit 1; }
fi

stamp="$(date +%Y%m%d-%H%M%S)"
LOGS="$ROOT/logs/rebuild-$stamp"
[ $dry -eq 1 ] || mkdir -p "$LOGS"
fmt() { printf '%dh %02dm %02ds' $(($1 / 3600)) $(($1 % 3600 / 60)) $(($1 % 60)); }

echo "Rebuilding:$run"
[ $dry -eq 1 ] || echo "Logs: logs/rebuild-$stamp/"
[ -n "$workers" ] && echo "Workers per step: $workers"
echo

if [ $tests -eq 1 ] && [ $dry -eq 0 ]; then
  echo "== tests"
  if ! $PY -m pytest -q 2>&1 | tee "$LOGS/tests.log" | tail -3; then :; fi
  if ! grep -q " passed" "$LOGS/tests.log" || grep -qE "[0-9]+ (failed|error)" "$LOGS/tests.log"; then
    echo "Tests failed: see logs/rebuild-$stamp/tests.log (or run with --no-tests to go ahead anyway)." >&2
    exit 1
  fi
  echo
fi

total_start=$SECONDS
summary=""
for s in $run; do
  cmd="$(cmd_for "$s")"
  if [ -n "$workers" ]; then case "$WORKER_STEPS" in *" $s "*) cmd="$cmd --workers $workers" ;; esac; fi
  echo "== $s: $(what_for "$s")"
  echo "   $cmd"
  if [ $dry -eq 1 ]; then continue; fi
  t0=$SECONDS
  if ! PYTHON="$PY" $cmd 2>&1 | tee "$LOGS/$s.log"; then
    echo >&2
    echo "Step '$s' failed after $(fmt $((SECONDS - t0))). Last lines of logs/rebuild-$stamp/$s.log:" >&2
    tail -20 "$LOGS/$s.log" >&2
    echo >&2
    echo "Fix it, then carry on with: scripts/rebuild_all.sh --from $s --no-tests" >&2
    exit 1
  fi
  took=$((SECONDS - t0))
  summary="$summary$(printf '   %-9s %s' "$s" "$(fmt $took)")
"
  echo "   done in $(fmt $took)"
  echo
done
[ $dry -eq 1 ] && exit 0

echo "== summary"
printf '%s' "$summary"
echo "   total     $(fmt $((SECONDS - total_start)))"
echo
echo "Tiles in web/public/tiles/:"
ls -lh web/public/tiles/ | awk 'NR > 1 {printf "   %-22s %s\n", $9, $5}'
echo
echo "Next: cd web && npm run dev, then hard-reload (Ctrl/Cmd + Shift + R)."
echo "Upload web/public/tiles/ to R2; the .tif files in data/ stay local."
